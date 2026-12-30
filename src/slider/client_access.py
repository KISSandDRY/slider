"""Client admission, IP-lock roaming, moderation (mute/ban), and MAC trust manager."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
import contextlib
import logging
import secrets
import threading
import time

from ._security import const_eq, extract_cookie_value
from .admin_policy import AdminAuthPolicy
from .client_info import ClientResolver
from .config import VALID_JOIN_POLICIES, RemoteConfig
from .network import is_local_host_ip, is_loopback_host
from .presence import PresenceHub
from .trust_store import TrustStore, normalize_mac

logger = logging.getLogger(__name__)

MAX_ADMITTED_IPS = 512
VALID_ASSIGNABLE_ROLES = frozenset({"moderator", "presenter", "viewer"})
MAX_TIMED_DURATION_S = 86_400.0 * 7.0  # 7 days max for timed mute/ban
ADMIN_OFFLINE_RECLAIM_S = 300.0  # Auto-release claimed admin only after 5 min offline


def role_capabilities(role: str, *, moderator_can_moderate_clients: bool = False) -> dict[str, bool]:
    """Return the capability matrix for *role* (host/admin, moderator, presenter, viewer).

    Moderators are strictly scoped to Q&A triage only.
    """
    _ = moderator_can_moderate_clients
    norm = role.strip().lower()
    is_admin = norm in ("host", "admin")
    is_mod = norm == "moderator"
    is_pres = norm == "presenter"
    return {
        "can_manage_server": is_admin,
        "can_moderate_qa": is_admin or is_mod,
        "can_wipe_paint": is_admin,
        "can_moderate_clients": is_admin,
        "can_control_stage": is_admin or is_pres,
        "can_view_notes": is_admin or is_pres,
        "can_use_qa": True,
        "can_react": True,
    }


class ClientAccessManager:
    """Thread-safe coordinator for client admission, roaming cookies, bans, mutes, and trust."""

    def __init__(
        self,
        *,
        config: RemoteConfig,
        admin_policy: AdminAuthPolicy,
        client_resolver: ClientResolver,
        presence: PresenceHub,
        get_trust_store: Callable[[], TrustStore | None],
        ctl_secret: str,
        on_client_locked: Callable[[str], None] | None,
        on_notify: Callable[[], None],
        is_local_host_fn: Callable[[str], bool] = is_local_host_ip,
        initial_authorized_ip: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        token_validator: Callable[[str], tuple[str, int]] | None = None,
    ) -> None:
        self._config = config
        self._admin_policy = admin_policy
        self._client_resolver = client_resolver
        self._presence = presence
        self._get_trust_store = get_trust_store
        self._ctl_secret = ctl_secret
        self._on_client_locked = on_client_locked
        self._on_notify = on_notify
        self._is_local_host = is_local_host_fn
        self._clock = clock
        self._token_validator = token_validator

        self._ip_lock = threading.Lock()
        self.authorized_ip: str | None = initial_authorized_ip
        self.join_policy: str = config.join_policy
        self.auto_viewer_on_connect: bool = bool(
            config.auto_viewer_on_connect or config.join_policy == "viewer"
        )
        self.max_clients: int = int(config.max_clients)
        self.moderator_can_moderate_clients: bool = False
        self.clients_muted: bool = False
        self._admitted_ips: OrderedDict[str, None] = OrderedDict()
        self._client_cookies: OrderedDict[str, str] = OrderedDict()
        self._ip_to_cookie: dict[str, str] = {}
        self._banned_client_cookies: OrderedDict[str, str] = OrderedDict()
        self._authorized_client_cookie: str | None = None
        self._authorized_mac: str = ""
        self._admin_client_cookie: str | None = None
        self._admin_mac: str = ""
        self._admin_offline_since: float | None = None
        self._banned_ips: set[str] = set()
        self._muted_ips: set[str] = set()
        self._unmuted_ips: set[str] = set()
        self._viewer_ips: set[str] = set()
        self._moderator_ips: set[str] = set()
        self._paint_blocked_ips: set[str] = set()
        self._mute_until: dict[str, float] = {}
        self._ban_until: dict[str, float] = {}
        self._role_invite_codes: dict[str, str] = {
            "admin": secrets.token_urlsafe(12),
            "presenter": secrets.token_urlsafe(12),
            "moderator": secrets.token_urlsafe(12),
            "viewer": secrets.token_urlsafe(12),
        }

    def _prune_expired_locked(self) -> bool:
        """Expire any elapsed temporary mutes or bans; return True if state changed."""
        now = float(self._clock())
        changed = False
        expired_mutes = [ip for ip, until in self._mute_until.items() if now >= until]
        for ip in expired_mutes:
            self._mute_until.pop(ip, None)
            if ip in self._muted_ips:
                self._muted_ips.discard(ip)
                changed = True
        expired_bans = [ip for ip, until in self._ban_until.items() if now >= until]
        for ip in expired_bans:
            self._ban_until.pop(ip, None)
            if ip in self._banned_ips:
                self._banned_ips.discard(ip)
                stale_cookies = [
                    tok for tok, owner_ip in self._banned_client_cookies.items() if owner_ip == ip
                ]
                for tok in stale_cookies:
                    self._banned_client_cookies.pop(tok, None)
                changed = True
        return changed

    def resolve_role_invite_code(self, code: str) -> str | None:
        """Constant-time lookup mapping an opaque role invite code to its assignable role."""
        cleaned = code.strip()
        if not cleaned:
            return None
        matched: str | None = None
        for role, secret_code in self._role_invite_codes.items():
            if const_eq(cleaned, secret_code):
                matched = role
        return matched

    def get_role_invite_codes(self) -> dict[str, str]:
        return dict(self._role_invite_codes)

    def note_client_offline(self, client_ip: str) -> None:
        """Record when the active Admin disconnects so stale admin claims expire after 5 min."""
        if not client_ip or self._is_local_host(client_ip):
            return
        with self._ip_lock, self._admin_policy._admin_lock:
            if (
                self._config.admin_mode == "first"
                and self._admin_policy.admin_ip == client_ip
                and self._admin_offline_since is None
            ):
                self._admin_offline_since = self._clock()

    def _maybe_release_stale_admin_locked(self) -> bool:
        """Release first-join Admin claim only if Admin has been continuously offline >= 5 min."""
        if self._config.admin_mode != "first" or self._admin_policy.admin_ip is None:
            self._admin_offline_since = None
            return False
        adm_ip = self._admin_policy.admin_ip
        if self._presence.is_online(adm_ip):
            self._admin_offline_since = None
            return False
        now = self._clock()
        if self._admin_offline_since is None:
            self._admin_offline_since = now
            return False
        if (now - self._admin_offline_since) < ADMIN_OFFLINE_RECLAIM_S:
            return False
        logger.warning(
            "Admin %s offline for >= %ds; releasing admin claim so a new admin can join.",
            adm_ip,
            int(ADMIN_OFFLINE_RECLAIM_S),
        )
        self._admin_policy.admin_ip = None
        self._admin_client_cookie = None
        self._admin_mac = ""
        self._admin_offline_since = None
        if self.authorized_ip == adm_ip:
            self.authorized_ip = None
            self._authorized_client_cookie = None
            self._authorized_mac = ""
        self._role_invite_codes["admin"] = secrets.token_urlsafe(9)
        return True

    def reset_admin_claim(self) -> str | None:
        """Host-triggered reset releasing the current Admin and rotating the 1-use Admin QR."""
        with self._ip_lock, self._admin_policy._admin_lock:
            prev = self._admin_policy.admin_ip
            self._admin_policy.admin_ip = None
            self._admin_client_cookie = None
            self._admin_mac = ""
            self._admin_offline_since = None
            if prev and self.authorized_ip == prev:
                self.authorized_ip = None
                self._authorized_client_cookie = None
                self._authorized_mac = ""
            self._role_invite_codes["admin"] = secrets.token_urlsafe(9)
        logger.info("Admin role claim reset by host (previous admin=%s)", prev or "none")
        self._on_notify()
        return prev

    def admin_offline_seconds(self) -> int:
        with self._ip_lock, self._admin_policy._admin_lock:
            if self._admin_offline_since is None or self._admin_policy.admin_ip is None:
                return 0
            return max(0, int(self._clock() - self._admin_offline_since))

    def diagnose_rejection_reason(
        self,
        token_segment: str,
        client_ip: str,
        *,
        cookie_header: str = "",
        role_invite_code: str = "",
    ) -> tuple[str, str]:
        """Return a machine-readable ``(error_code, message)`` explaining why *client_ip* was rejected."""
        if not self._token_segment_valid(token_segment):
            return (
                "token_expired",
                "Session link expired or invalid. Scan the current QR code on the host.",
            )
        incoming_cookie = extract_cookie_value(cookie_header, "slider_client")
        invited_role = self.resolve_role_invite_code(role_invite_code) if role_invite_code else None
        with self._ip_lock, self._admin_policy._admin_lock:
            self._prune_expired_locked()
            self._maybe_release_stale_admin_locked()
            if client_ip in self._banned_ips or (
                incoming_cookie and self._is_cookie_banned_locked(incoming_cookie)
            ):
                return ("client_banned", "You have been removed from this session by the host.")
            if (
                invited_role == "admin"
                and self._admin_policy.admin_ip is not None
                and self._admin_policy.admin_ip != client_ip
            ):
                return (
                    "admin_already_claimed",
                    "Admin QR has already been claimed by another device. Ask the host to reset Admin.",
                )
            if (
                self._config.lock_ip
                and not self._is_local_host(client_ip)
                and self.authorized_ip is not None
                and client_ip != self.authorized_ip
            ):
                return (
                    "single_client_locked",
                    "Room is in Single-Client Mode (locked to another device). Ask the host to switch to Multi-Client Mode.",
                )
            if self.join_policy == "reject" and client_ip not in self._admitted_ips:
                return (
                    "join_rejected",
                    "The host is currently rejecting new joiners. Ask the host to allow new clients.",
                )
        return ("forbidden", "Access denied by host policy.")

    @property
    def trust_store(self) -> TrustStore | None:
        return self._get_trust_store()

    @staticmethod
    def _normalize_roam_mac(raw_mac: str | None) -> str:
        if not raw_mac:
            return ""
        try:
            return normalize_mac(raw_mac)
        except ValueError:
            return ""

    def _find_cookie_locked(self, candidate: str) -> str | None:
        if not candidate:
            return None
        matched: str | None = None
        for tok in self._client_cookies:
            if const_eq(candidate, tok):
                matched = tok
        return matched

    def _is_cookie_banned_locked(self, candidate: str) -> bool:
        if not candidate:
            return False
        banned = False
        for tok in self._banned_client_cookies:
            if const_eq(candidate, tok):
                banned = True
        return banned

    def _bind_client_cookie_locked(self, client_ip: str, existing_cookie: str | None = None) -> str:
        prev_tok = self._ip_to_cookie.get(client_ip)
        tok = existing_cookie or prev_tok
        if not tok:
            tok = secrets.token_urlsafe(24)
        # Evict any stale cookie previously bound to client_ip so DHCP IP reuse cannot hijack it.
        if prev_tok and prev_tok != tok and self._client_cookies.get(prev_tok) == client_ip:
            self._client_cookies.pop(prev_tok, None)
        self._client_cookies[tok] = client_ip
        self._client_cookies.move_to_end(tok)
        self._ip_to_cookie[client_ip] = tok
        while len(self._client_cookies) > MAX_ADMITTED_IPS:
            evicted_tok, evicted_ip = next(iter(self._client_cookies.items()))
            if evicted_tok in (self._authorized_client_cookie, self._admin_client_cookie):
                self._client_cookies.move_to_end(evicted_tok)
                if len(self._client_cookies) <= 2:
                    break
                continue
            self._client_cookies.pop(evicted_tok, None)
            if self._ip_to_cookie.get(evicted_ip) == evicted_tok:
                self._ip_to_cookie.pop(evicted_ip, None)
        return tok

    def get_client_cookie_for_ip(self, client_ip: str) -> str:
        """Return the bound ``slider_client`` cookie token for *client_ip*, if any."""
        if not client_ip or self._is_local_host(client_ip):
            return ""
        with self._ip_lock:
            return self._ip_to_cookie.get(client_ip, "")

    def is_mac_trusted(self, mac: str | None) -> bool:
        return bool(self.trust_store is not None and self.trust_store.is_trusted(mac))

    def is_ip_trusted(self, client_ip: str) -> bool:
        if self._is_local_host(client_ip):
            return True
        if self.trust_store is None:
            return False
        mac = self._client_resolver.resolve_mac_quick(client_ip)
        return self.trust_store.is_trusted(mac)

    def _try_roam_locked(
        self,
        client_ip: str,
        *,
        matched_cookie: str | None,
        candidate_mac: str,
    ) -> tuple[str | None, str, bool, bool, str | None, bool]:
        """Detect a roaming known device under ``_ip_lock`` + ``_admin_lock``.

        Returns ``(roamed_from_ip, roam_reason, migrated_lock, migrated_admin, carried_cookie, rejected)``.
        """
        prev_ip = self._client_cookies.get(matched_cookie) if matched_cookie is not None else None
        # Reject stale cookies whose previous IP has since been bound to a different session cookie.
        if prev_ip is not None and self._ip_to_cookie.get(prev_ip) not in (None, matched_cookie):
            prev_ip = None
        matches_auth_cookie = bool(
            matched_cookie is not None
            and self._authorized_client_cookie is not None
            and matched_cookie == self._authorized_client_cookie
        )
        matches_admin_cookie = bool(
            matched_cookie is not None
            and self._admin_client_cookie is not None
            and matched_cookie == self._admin_client_cookie
        )
        matches_auth_mac = bool(
            matched_cookie is None
            and candidate_mac
            and self._authorized_mac
            and candidate_mac == self._authorized_mac
            and self.authorized_ip
            and self.authorized_ip != client_ip
            and not self._presence.is_online(self.authorized_ip)
        )

        roamed_from_ip: str | None = None
        roam_reason = ""
        if prev_ip and prev_ip != client_ip:
            roamed_from_ip = prev_ip
            roam_reason = "session cookie"
        elif matches_auth_mac and self.authorized_ip:
            roamed_from_ip = self.authorized_ip
            roam_reason = "MAC address"

        if roamed_from_ip is None:
            return None, "", False, False, matched_cookie, False
        if roamed_from_ip in self._banned_ips:
            return None, "", False, False, matched_cookie, True

        # Clear any stale flags left on client_ip by a previous DHCP tenant before migrating.
        self._muted_ips.discard(client_ip)
        self._mute_until.pop(client_ip, None)
        self._unmuted_ips.discard(client_ip)
        self._viewer_ips.discard(client_ip)
        self._moderator_ips.discard(client_ip)
        self._paint_blocked_ips.discard(client_ip)
        self._ban_until.pop(client_ip, None)

        if roamed_from_ip in self._muted_ips:
            self._muted_ips.discard(roamed_from_ip)
            self._muted_ips.add(client_ip)
            if roamed_from_ip in self._mute_until:
                self._mute_until[client_ip] = self._mute_until.pop(roamed_from_ip)
        if roamed_from_ip in self._unmuted_ips:
            self._unmuted_ips.discard(roamed_from_ip)
            self._unmuted_ips.add(client_ip)
        if roamed_from_ip in self._viewer_ips:
            self._viewer_ips.discard(roamed_from_ip)
            self._viewer_ips.add(client_ip)
        if roamed_from_ip in self._moderator_ips:
            self._moderator_ips.discard(roamed_from_ip)
            self._moderator_ips.add(client_ip)
        if roamed_from_ip in self._paint_blocked_ips:
            self._paint_blocked_ips.discard(roamed_from_ip)
            self._paint_blocked_ips.add(client_ip)
        if roamed_from_ip in self._ban_until:
            self._ban_until[client_ip] = self._ban_until.pop(roamed_from_ip)
        self._admitted_ips.pop(roamed_from_ip, None)

        migrated_lock = False
        if matches_auth_cookie or matches_auth_mac:
            self.authorized_ip = client_ip
            if candidate_mac:
                self._authorized_mac = candidate_mac
            migrated_lock = True

        # Admin role migration strictly requires the HttpOnly admin session cookie.
        migrated_admin = False
        if matched_cookie is not None and self._config.admin_mode == "first" and matches_admin_cookie:
            self._admin_policy.admin_ip = client_ip
            self._muted_ips.discard(client_ip)
            if candidate_mac:
                self._admin_mac = candidate_mac
            migrated_admin = True

        carried_cookie = matched_cookie
        if carried_cookie is not None and self._ip_to_cookie.get(roamed_from_ip) == carried_cookie:
            self._ip_to_cookie.pop(roamed_from_ip, None)
        return roamed_from_ip, roam_reason, migrated_lock, migrated_admin, carried_cookie, False

    def _bind_admitted_session_locked(
        self,
        client_ip: str,
        *,
        matched_cookie: str | None,
        candidate_mac: str,
    ) -> None:
        bound_tok = self._bind_client_cookie_locked(client_ip, existing_cookie=matched_cookie)
        if self.authorized_ip == client_ip:
            self._authorized_client_cookie = bound_tok
            if candidate_mac:
                self._authorized_mac = candidate_mac
        if self._config.admin_mode == "first" and self._admin_policy.admin_ip == client_ip:
            self._admin_client_cookie = bound_tok
            if candidate_mac:
                self._admin_mac = candidate_mac

    def _apply_new_client_policy_locked(
        self, client_ip: str, *, newly_locked: bool, invited_role: str | None = None
    ) -> tuple[bool, bool]:
        """Enforce max_clients and join_policy for new non-trusted remote clients."""
        if self.max_clients > 0:
            active_remote = sum(
                1
                for ip in self._admitted_ips
                if not self._is_local_host(ip) and ip not in self._banned_ips
            )
            if active_remote >= self.max_clients:
                if newly_locked:
                    self.authorized_ip = None
                return False, False
        if invited_role in VALID_ASSIGNABLE_ROLES:
            return True, False
        if self.join_policy == "reject":
            if newly_locked:
                self.authorized_ip = None
            return False, False
        if self.join_policy == "viewer" or self.auto_viewer_on_connect:
            self._viewer_ips.add(client_ip)
            self._unmuted_ips.discard(client_ip)
            return True, True
        if self.join_policy == "muted":
            self._muted_ips.add(client_ip)
            self._unmuted_ips.discard(client_ip)
            return True, True
        return True, False

    def _current_role_locked(self, client_ip: str) -> str:
        """Return the current assigned role for an already-admitted *client_ip* under locks."""
        if self._is_local_host(client_ip):
            return "host"
        if self._admin_policy.admin_ip == client_ip:
            return "admin"
        if client_ip not in self._admitted_ips:
            return ""
        if client_ip in self._moderator_ips:
            return "moderator"
        if client_ip in self._viewer_ips:
            return "viewer"
        return "presenter"

    def _should_apply_invited_role_locked(
        self, client_ip: str, invited_role: str, *, already_admitted: bool
    ) -> bool:
        """Never downgrade (or overwrite peer) roles for already-admitted clients via join/invite links.

        - Admin stays Admin (only Host reset / Host role change / Admin transfer can demote Admin).
        - Presenter and Moderator keep their permissions unless changed by Admin or Host.
        - New clients (or Viewers upgrading to Moderator/Presenter) receive the invited role.
        """
        if invited_role not in VALID_ASSIGNABLE_ROLES:
            return False
        if self._is_local_host(client_ip) or self._admin_policy.admin_ip == client_ip:
            return False
        if not already_admitted:
            return True
        cur = self._current_role_locked(client_ip)
        if not cur:
            return True
        if cur in ("host", "admin", "presenter", "moderator"):
            return False
        # cur == "viewer": allow upgrading to moderator or presenter, never redundant/lower.
        return invited_role in ("moderator", "presenter")

    def _admit_locked(
        self,
        client_ip: str,
        *,
        is_host_client: bool,
        incoming_cookie: str,
        candidate_mac: str,
        trusted: bool,
        invited_role: str | None = None,
    ) -> tuple[bool, bool, bool, bool, bool, str | None, str, bool, bool]:
        self._prune_expired_locked()
        self._maybe_release_stale_admin_locked()
        if client_ip in self._banned_ips or (
            incoming_cookie and self._is_cookie_banned_locked(incoming_cookie)
        ):
            return False, False, False, False, False, None, "", False, False

        # Single-use Admin QR: reject 2nd device once Admin is already claimed
        if (
            invited_role == "admin"
            and not is_host_client
            and self._admin_policy.admin_ip is not None
            and self._admin_policy.admin_ip != client_ip
        ):
            return False, False, False, False, False, None, "", False, False

        if self._admin_policy.admin_ip == client_ip:
            self._admin_offline_since = None

        matched_cookie = self._find_cookie_locked(incoming_cookie) if incoming_cookie else None
        already_admitted = client_ip in self._admitted_ips
        roamed_from_ip: str | None = None
        roam_reason = ""
        migrated_lock = False
        migrated_admin = False
        if not is_host_client:
            (
                roamed_from_ip,
                roam_reason,
                migrated_lock,
                migrated_admin,
                matched_cookie,
                roam_rejected,
            ) = self._try_roam_locked(
                client_ip, matched_cookie=matched_cookie, candidate_mac=candidate_mac
            )
            if roam_rejected:
                return False, False, False, False, False, None, "", False, False
            if roamed_from_ip is not None:
                already_admitted = True

        newly_locked = False
        if self._config.lock_ip and not is_host_client:
            if self.authorized_ip is None:
                self.authorized_ip = client_ip
                newly_locked = True
            if client_ip != self.authorized_ip:
                return False, False, False, False, False, None, "", False, False

        can_claim_first_admin = (
            self._config.admin_mode == "first"
            and not is_host_client
            and self._admin_policy.admin_ip is None
        )
        muted_by_policy = False
        if not already_admitted and not is_host_client and not can_claim_first_admin and not trusted:
            ok, muted_by_policy = self._apply_new_client_policy_locked(
                client_ip, newly_locked=newly_locked, invited_role=invited_role
            )
            if not ok:
                return False, False, False, False, False, None, "", False, False

        self._admitted_ips[client_ip] = None
        self._admitted_ips.move_to_end(client_ip)
        while len(self._admitted_ips) > MAX_ADMITTED_IPS:
            self._admitted_ips.popitem(last=False)

        assigned_admin = False
        if can_claim_first_admin and invited_role in (None, "admin"):
            self._admin_policy.admin_ip = client_ip
            self._admin_offline_since = None
            self._muted_ips.discard(client_ip)
            self._viewer_ips.discard(client_ip)
            self._moderator_ips.discard(client_ip)
            assigned_admin = True
        elif (
            not is_host_client
            and invited_role is not None
            and self._should_apply_invited_role_locked(
                client_ip, invited_role, already_admitted=already_admitted
            )
        ):
            self._apply_role_locked(client_ip, invited_role)

        if not is_host_client:
            self._bind_admitted_session_locked(
                client_ip, matched_cookie=matched_cookie, candidate_mac=candidate_mac
            )

        return (
            True,
            already_admitted,
            muted_by_policy,
            newly_locked,
            assigned_admin,
            roamed_from_ip,
            roam_reason,
            migrated_lock,
            migrated_admin,
        )

    def _apply_role_locked(self, client_ip: str, role: str) -> None:
        self._viewer_ips.discard(client_ip)
        self._moderator_ips.discard(client_ip)
        if role == "viewer":
            self._viewer_ips.add(client_ip)
            self._unmuted_ips.discard(client_ip)
        elif role == "moderator":
            self._moderator_ips.add(client_ip)
            self._unmuted_ips.discard(client_ip)
        elif role == "presenter":
            self._muted_ips.discard(client_ip)
            self._mute_until.pop(client_ip, None)
            self._unmuted_ips.add(client_ip)

    def _token_segment_valid(self, token_segment: str) -> bool:
        if not token_segment:
            return False
        if self._token_validator is not None:
            status, _rem = self._token_validator(token_segment)
            return status != "invalid"
        return const_eq(token_segment, self._config.token)

    def check_pre_admission(self, token_segment: str, client_ip: str) -> bool:
        """Validate token + ban list only, WITHOUT admitting, IP-locking, or claiming first admin.

        Used while a client still has to pass the Join PIN gate so an attacker who only
        knows the URL cannot hijack first-join Admin or the IP lock before entering the PIN.
        """
        if not self._token_segment_valid(token_segment):
            return False
        with self._ip_lock:
            self._prune_expired_locked()
            return client_ip not in self._banned_ips

    def authorize(
        self,
        token_segment: str,
        client_ip: str,
        *,
        user_agent: str = "",
        ctl_header: str = "",
        cookie_header: str = "",
        role_invite_code: str = "",
    ) -> bool:
        """Verify URL token, ban list, join policy, IP lock, roaming session, and first-admin role."""
        if not self._token_segment_valid(token_segment):
            return False

        if (
            is_loopback_host(client_ip)
            and ctl_header
            and self._ctl_secret
            and const_eq(ctl_header.strip(), self._ctl_secret)
        ):
            return True

        invited_role = self.resolve_role_invite_code(role_invite_code) if role_invite_code else None
        is_host_client = self._is_local_host(client_ip)
        incoming_cookie = "" if is_host_client else extract_cookie_value(cookie_header, "slider_client")
        with self._ip_lock:
            self._prune_expired_locked()
            if client_ip in self._banned_ips:
                return False
            already_admitted = client_ip in self._admitted_ips
            policy = self.join_policy
            needs_mac_probe = (
                not already_admitted
                or (self.authorized_ip == client_ip and not self._authorized_mac)
                or (
                    self._config.admin_mode == "first"
                    and self._admin_policy.admin_ip == client_ip
                    and not self._admin_mac
                )
            )

        candidate_mac = ""
        if not is_host_client and needs_mac_probe:
            candidate_mac = self._normalize_roam_mac(self._client_resolver.resolve_mac_quick(client_ip))

        trusted = (
            self.is_ip_trusted(client_ip)
            if (not already_admitted and not is_host_client and policy != "allow")
            else False
        )

        with self._ip_lock, self._admin_policy._admin_lock:
            (
                allowed,
                already_admitted,
                muted_by_policy,
                newly_locked,
                assigned_admin,
                roamed_from_ip,
                roam_reason,
                migrated_lock,
                migrated_admin,
            ) = self._admit_locked(
                client_ip,
                is_host_client=is_host_client,
                incoming_cookie=incoming_cookie,
                candidate_mac=candidate_mac,
                trusted=trusted,
                invited_role=invited_role,
            )
            if not allowed:
                return False

        if roamed_from_ip is not None:
            import hashlib as _hashlib

            dev_id = (
                _hashlib.sha256(incoming_cookie.encode("utf-8")).hexdigest()[:16]
                if incoming_cookie
                else ""
            )
            # Atomically unbind & drop old WS/SSE streams FIRST so their cleanup threads
            # cannot re-mark roamed_from_ip offline or recreate a ghost ClientIdentity.
            self._presence.retire_roamed_ip(roamed_from_ip)
            self._client_resolver.merge_roamed_client(roamed_from_ip, client_ip, device_id=dev_id)

        needs_identity = bool(
            muted_by_policy or newly_locked or assigned_admin or roamed_from_ip is not None
        )
        if (
            already_admitted
            and not needs_identity
            and self._client_resolver.is_enriched(client_ip, user_agent=user_agent)
        ):
            self._client_resolver.touch_fast(client_ip)
            self._presence.record_client_activity(client_ip)
            return True

        identity = self._client_resolver.observe(client_ip, user_agent=user_agent)
        if not is_host_client:
            bound_cookie = self.get_client_cookie_for_ip(client_ip)
            if bound_cookie:
                import hashlib as _hashlib

                self._client_resolver.set_device_id(
                    client_ip, _hashlib.sha256(bound_cookie.encode("utf-8")).hexdigest()[:16]
                )
        observed_mac = self._normalize_roam_mac(identity.mac)
        if observed_mac and not is_host_client:
            with self._ip_lock, self._admin_policy._admin_lock:
                if self.authorized_ip == client_ip:
                    self._authorized_mac = observed_mac
                if self._config.admin_mode == "first" and self._admin_policy.admin_ip == client_ip:
                    self._admin_mac = observed_mac
        self._presence.record_client_activity(client_ip)
        self._log_authorization_events(
            identity_tag=identity.format_log_tag(),
            client_ip=client_ip,
            roamed_from_ip=roamed_from_ip,
            roam_reason=roam_reason,
            migrated_lock=migrated_lock,
            migrated_admin=migrated_admin,
            muted_by_policy=muted_by_policy,
            newly_locked=newly_locked,
            assigned_admin=assigned_admin,
        )
        return True

    def _log_authorization_events(
        self,
        *,
        identity_tag: str,
        client_ip: str,
        roamed_from_ip: str | None,
        roam_reason: str,
        migrated_lock: bool,
        migrated_admin: bool,
        muted_by_policy: bool,
        newly_locked: bool,
        assigned_admin: bool,
    ) -> None:
        if roamed_from_ip is not None:
            parts = [p for p, ok in (("ip_lock", migrated_lock), ("admin", migrated_admin)) if ok]
            suffix = f" ({', '.join(parts)})" if parts else ""
            logger.info(
                "Client IP roamed %s -> %s via %s%s: %s",
                roamed_from_ip,
                client_ip,
                roam_reason,
                suffix,
                identity_tag,
            )
            self._on_notify()
        if muted_by_policy:
            logger.info("Client %s joined muted by default join policy", identity_tag)
        if newly_locked:
            logger.info("Remote locked to device: %s", identity_tag)
            if self._on_client_locked is not None:
                self._on_client_locked(identity_tag)
        if assigned_admin:
            logger.info("Admin role assigned to first connected device: %s", identity_tag)

    def is_banned_request(self, client_ip: str, *, cookie_header: str = "") -> bool:
        """Return True when *client_ip* or its ``slider_client`` cookie is currently banned."""
        incoming_cookie = extract_cookie_value(cookie_header, "slider_client")
        with self._ip_lock:
            self._prune_expired_locked()
            if client_ip in self._banned_ips:
                return True
            return bool(incoming_cookie and self._is_cookie_banned_locked(incoming_cookie))

    def admit_from_short_lived_invite(
        self,
        client_ip: str,
        *,
        role: str,
        user_agent: str = "",
        cookie_header: str = "",
    ) -> str:
        """Admit *client_ip* directly via a validated short-lived/single-use QR invite."""
        is_host_client = self._is_local_host(client_ip)
        incoming_cookie = extract_cookie_value(cookie_header, "slider_client")
        with self._ip_lock, self._admin_policy._admin_lock:
            self._prune_expired_locked()
            if client_ip in self._banned_ips or (
                incoming_cookie and self._is_cookie_banned_locked(incoming_cookie)
            ):
                raise PermissionError("This device is banned.")
            # Preserve existing higher/peer role (Admin/Presenter/Moderator) — never downgrade via invite.
            already_admitted = client_ip in self._admitted_ips
            should_apply_role = not is_host_client and self._should_apply_invited_role_locked(
                client_ip, role, already_admitted=already_admitted
            )
            self._admitted_ips[client_ip] = None
            self._admitted_ips.move_to_end(client_ip)
            while len(self._admitted_ips) > MAX_ADMITTED_IPS:
                self._admitted_ips.popitem(last=False)
            if not is_host_client:
                if should_apply_role:
                    self._apply_role_locked(client_ip, role)
                bound_cookie = self._bind_client_cookie_locked(client_ip)
            else:
                bound_cookie = ""
        self._client_resolver.observe(client_ip, user_agent=user_agent)
        self._presence.record_client_activity(client_ip)
        self._on_notify()
        return bound_cookie

    def is_admin_request(self, client_ip: str, cookie_header: str = "", ctl_header: str = "") -> bool:
        with self._ip_lock:
            self._prune_expired_locked()
            if client_ip in self._banned_ips:
                return False
        if (
            ctl_header
            and self._ctl_secret
            and is_loopback_host(client_ip)
            and const_eq(ctl_header.strip(), self._ctl_secret)
        ):
            return True
        return self._admin_policy.is_admin_request(client_ip, cookie_header)

    def is_moderator_or_admin_request(
        self, client_ip: str, cookie_header: str = "", ctl_header: str = ""
    ) -> bool:
        """Return True for Host, Admin, or assigned Moderator (not banned)."""
        if self.is_admin_request(client_ip, cookie_header, ctl_header):
            return True
        with self._ip_lock:
            if client_ip in self._banned_ips:
                return False
            return client_ip in self._moderator_ips

    def can_moderate_clients_request(
        self, client_ip: str, cookie_header: str = "", ctl_header: str = ""
    ) -> bool:
        """Return True strictly for Admin/Host (Moderators are scoped to Q&A triage only)."""
        return self.is_admin_request(client_ip, cookie_header, ctl_header)

    def is_client_viewer(self, client_ip: str, cookie_header: str = "") -> bool:
        """Return True when *client_ip* is assigned the read-only Viewer role."""
        if self._is_local_host(client_ip) or self.is_admin_request(client_ip, cookie_header):
            return False
        with self._ip_lock:
            return client_ip in self._viewer_ips

    def get_client_role(self, client_ip: str, cookie_header: str = "") -> str:
        """Return ``'host'``, ``'admin'``, ``'moderator'``, ``'presenter'``, or ``'viewer'``."""
        if self._is_local_host(client_ip):
            return "host"
        if self.is_admin_request(client_ip, cookie_header):
            return "admin"
        with self._ip_lock:
            if client_ip in self._moderator_ips:
                return "moderator"
            if client_ip in self._viewer_ips:
                return "viewer"
        return "presenter"

    def get_client_capabilities(self, client_ip: str, cookie_header: str = "") -> dict[str, bool]:
        role = self.get_client_role(client_ip, cookie_header)
        with self._ip_lock:
            delegated = self.moderator_can_moderate_clients
        return role_capabilities(role, moderator_can_moderate_clients=delegated)

    def is_client_explicitly_muted(self, client_ip: str, cookie_header: str = "") -> bool:
        """Return True when *client_ip* is actively silenced (individually muted or global mute-all).

        Unlike ``is_client_muted()``, this returns False for unmuted Viewers and Moderators so
        they can participate in Live Q&A and Audience Reactions while silenced clients cannot.
        """
        if self._is_local_host(client_ip):
            return False
        with self._ip_lock:
            self._prune_expired_locked()
            if client_ip in self._muted_ips:
                return True
            all_muted = self.clients_muted
            explicitly_unmuted = client_ip in self._unmuted_ips
        if not all_muted or explicitly_unmuted:
            return False
        return not self.is_admin_request(client_ip, cookie_header)

    def is_client_muted(self, client_ip: str, cookie_header: str = "") -> bool:
        with self._ip_lock:
            self._prune_expired_locked()
            individually_muted = client_ip in self._muted_ips
            is_viewer = client_ip in self._viewer_ips
            is_moderator = client_ip in self._moderator_ips
            all_muted = self.clients_muted
            explicitly_unmuted = client_ip in self._unmuted_ips
        if individually_muted:
            return True
        if is_viewer or is_moderator:
            return not self.is_admin_request(client_ip, cookie_header)
        if not all_muted or explicitly_unmuted:
            return False
        return not self.is_admin_request(client_ip, cookie_header)

    def is_client_paint_blocked(self, client_ip: str, cookie_header: str = "") -> bool:
        if self._is_local_host(client_ip):
            return False
        with self._ip_lock:
            if client_ip in self._paint_blocked_ips:
                return True
        return False

    def _release_admin_if_target_locked(self, ip: str) -> bool:
        """Clear active Admin claim when the Host kicks, bans, or demotes the current Admin."""
        with self._admin_policy._admin_lock:
            if self._admin_policy.admin_ip != ip:
                return False
            self._admin_policy.admin_ip = None
            self._admin_client_cookie = None
            self._admin_mac = ""
            self._admin_offline_since = None
            self._role_invite_codes["admin"] = secrets.token_urlsafe(9)
            return True

    def set_client_paint_blocked(
        self, target_ip: str, blocked: bool, *, caller_is_host: bool = False
    ) -> bool:
        ip = (
            self._validate_target_client(
                target_ip, verb="block drawing for", caller_is_host=caller_is_host
            )
            if blocked
            else target_ip.strip()
        )
        if not ip:
            raise ValueError("Target client IP is required.")
        with self._ip_lock:
            if blocked:
                self._paint_blocked_ips.add(ip)
            else:
                self._paint_blocked_ips.discard(ip)
        logger.info(
            "Client %s drawing %s by %s",
            ip,
            "blocked" if blocked else "allowed",
            "host" if caller_is_host else "admin",
        )
        self._on_notify()
        return bool(blocked)

    def snapshot_paint_blocked(self) -> set[str]:
        with self._ip_lock:
            return set(self._paint_blocked_ips)

    def set_client_role(self, target_ip: str, role: str, *, caller_is_host: bool = False) -> str:
        """Assign ``'moderator'``, ``'presenter'``, or ``'viewer'`` role to *target_ip*."""
        norm = role.strip().lower()
        if norm == "client":
            norm = "presenter"
        if norm not in VALID_ASSIGNABLE_ROLES:
            raise ValueError(f"Invalid role {role!r}; expected one of {sorted(VALID_ASSIGNABLE_ROLES)}.")
        ip = self._validate_target_client(
            target_ip, verb="change role on", caller_is_host=caller_is_host
        )
        with self._ip_lock:
            if caller_is_host:
                self._release_admin_if_target_locked(ip)
            self._apply_role_locked(ip, norm)
        logger.info("Client %s role set to %s by %s", ip, norm, "host" if caller_is_host else "admin")
        self._on_notify()
        return norm

    def set_moderator_delegation(self, enabled: bool) -> bool:
        """Moderators are strictly Q&A-only; client moderation remains Admin-only."""
        with self._ip_lock:
            self.moderator_can_moderate_clients = False
        self._on_notify()
        return False

    def set_client_viewer(
        self, target_ip: str, is_viewer: bool, *, caller_is_host: bool = False
    ) -> None:
        """Toggle the read-only Viewer role for *target_ip*."""
        self.set_client_role(
            target_ip, "viewer" if is_viewer else "presenter", caller_is_host=caller_is_host
        )

    def set_auto_viewer(self, enabled: bool) -> bool:
        """Toggle automatic Viewer assignment for newly connected non-admin clients."""
        with self._ip_lock:
            self.auto_viewer_on_connect = bool(enabled)
            if self.auto_viewer_on_connect and self.join_policy == "allow":
                self.join_policy = "viewer"
            elif not self.auto_viewer_on_connect and self.join_policy == "viewer":
                self.join_policy = "allow"
        logger.info("Auto-viewer on connect %s by admin", "enabled" if enabled else "disabled")
        self._on_notify()
        return bool(enabled)

    @staticmethod
    def _validate_duration_s(duration_s: float | None) -> float | None:
        if duration_s is None:
            return None
        if isinstance(duration_s, bool) or not isinstance(duration_s, int | float):
            raise ValueError("duration_s must be a positive number of seconds.")
        val = float(duration_s)
        if val <= 0:
            return None
        if val > MAX_TIMED_DURATION_S:
            raise ValueError(f"duration_s cannot exceed {int(MAX_TIMED_DURATION_S)} seconds.")
        return val

    def kick_all_guests(self, *, exclude_ip: str = "") -> list[str]:
        """Kick every admitted non-admin, non-host client (used on token rotation between talks)."""
        admin_ip = self._admin_policy.get_admin_ip()
        admin_ips = self._admin_policy.get_active_admin_ips()
        excl = exclude_ip.strip()
        with self._ip_lock:
            targets = [
                ip
                for ip in self._admitted_ips
                if ip != admin_ip and ip not in admin_ips and ip != excl and not self._is_local_host(ip)
            ]
        kicked: list[str] = []
        for ip in targets:
            with contextlib.suppress(ValueError):
                self.kick_client(ip)
                kicked.append(ip)
        return kicked

    def kick_client(self, target_ip: str, *, caller_is_host: bool = False) -> None:
        """Disconnect *target_ip* and revoke its session without permanently banning it."""
        ip = self._validate_target_client(target_ip, verb="kick", caller_is_host=caller_is_host)
        with self._ip_lock:
            if caller_is_host:
                self._release_admin_if_target_locked(ip)
            self._admitted_ips.pop(ip, None)
            self._viewer_ips.discard(ip)
            self._moderator_ips.discard(ip)
            self._muted_ips.discard(ip)
            self._mute_until.pop(ip, None)
            revoked_cookie = self._ip_to_cookie.pop(ip, None)
            if revoked_cookie:
                self._client_cookies.pop(revoked_cookie, None)
            if self.authorized_ip == ip:
                self.authorized_ip = None
                self._authorized_client_cookie = None
                self._authorized_mac = ""
        self._presence.drop_ws_for_ip(ip)
        self._presence.drop_sse_for_ip(ip)
        self._admin_policy.cancel_transfer_for_ip(ip, reason="kicked")
        logger.warning("Client %s kicked by %s", ip, "host" if caller_is_host else "admin")
        self._on_notify()

    def _validate_target_client(self, target_ip: str, *, verb: str, caller_is_host: bool = False) -> str:
        ip = target_ip.strip()
        if not ip:
            raise ValueError("Target client IP is required.")
        if self._is_local_host(ip):
            raise ValueError(f"Cannot {verb} the host address.")
        current_admin = self._admin_policy.get_admin_ip()
        if not caller_is_host and current_admin is not None and ip == current_admin:
            raise ValueError(f"Cannot {verb} the active Admin device.")
        return ip

    def set_client_banned(
        self,
        target_ip: str,
        banned: bool,
        *,
        duration_s: float | None = None,
        caller_is_host: bool = False,
    ) -> None:
        ip = (
            self._validate_target_client(target_ip, verb="ban", caller_is_host=caller_is_host)
            if banned
            else target_ip.strip()
        )
        if not ip:
            raise ValueError("Target client IP is required.")
        dur = self._validate_duration_s(duration_s) if banned else None
        now = float(self._clock())
        with self._ip_lock:
            if banned:
                if caller_is_host:
                    self._release_admin_if_target_locked(ip)
                self._banned_ips.add(ip)
                if dur is not None:
                    self._ban_until[ip] = now + dur
                else:
                    self._ban_until.pop(ip, None)
                self._admitted_ips.pop(ip, None)
                self._moderator_ips.discard(ip)
                revoked_cookie = self._ip_to_cookie.pop(ip, None)
                if revoked_cookie:
                    self._client_cookies.pop(revoked_cookie, None)
                    self._banned_client_cookies[revoked_cookie] = ip
                    self._banned_client_cookies.move_to_end(revoked_cookie)
                    while len(self._banned_client_cookies) > MAX_ADMITTED_IPS:
                        self._banned_client_cookies.popitem(last=False)
                if self.authorized_ip == ip:
                    self.authorized_ip = None
                    self._authorized_client_cookie = None
                    self._authorized_mac = ""
            else:
                self._banned_ips.discard(ip)
                self._ban_until.pop(ip, None)
                stale_cookies = [
                    tok for tok, owner_ip in self._banned_client_cookies.items() if owner_ip == ip
                ]
                for tok in stale_cookies:
                    self._banned_client_cookies.pop(tok, None)
        if banned:
            self._presence.drop_ws_for_ip(ip)
            self._presence.drop_sse_for_ip(ip)
            self._admin_policy.cancel_transfer_for_ip(ip, reason="banned")
        suffix = f" for {int(dur)}s" if dur is not None else ""
        logger.warning("Client %s %s%s", ip, "banned" if banned else "unbanned", suffix)
        self._on_notify()

    def set_client_muted(
        self,
        target_ip: str,
        muted: bool,
        *,
        duration_s: float | None = None,
        caller_is_host: bool = False,
    ) -> None:
        ip = (
            self._validate_target_client(target_ip, verb="mute", caller_is_host=caller_is_host)
            if muted
            else target_ip.strip()
        )
        if not ip:
            raise ValueError("Target client IP is required.")
        dur = self._validate_duration_s(duration_s) if muted else None
        now = float(self._clock())
        with self._ip_lock:
            if self.clients_muted:
                if muted:
                    self._unmuted_ips.discard(ip)
                    self._muted_ips.add(ip)
                else:
                    self._muted_ips.discard(ip)
                    self._unmuted_ips.add(ip)
            else:
                if muted:
                    self._muted_ips.add(ip)
                    self._unmuted_ips.discard(ip)
                else:
                    self._muted_ips.discard(ip)
            if muted and dur is not None:
                self._mute_until[ip] = now + dur
            else:
                self._mute_until.pop(ip, None)
        suffix = f" for {int(dur)}s" if dur is not None else ""
        logger.info("Client %s %s%s", ip, "muted" if muted else "unmuted", suffix)
        self._on_notify()

    def set_all_clients_muted(self, muted: bool) -> None:
        with self._ip_lock:
            self.clients_muted = muted
            self._muted_ips.clear()
            self._mute_until.clear()
            self._unmuted_ips.clear()
        logger.info(
            "All non-admin clients %s by admin",
            "muted (view-only mode)" if muted else "unmuted",
        )
        self._on_notify()

    def set_join_policy(self, policy: str) -> str:
        cleaned = policy.strip().lower()
        if cleaned not in VALID_JOIN_POLICIES:
            raise ValueError(
                f"Invalid join policy {policy!r}; expected one of {sorted(VALID_JOIN_POLICIES)}."
            )
        with self._ip_lock:
            self.join_policy = cleaned
            self.auto_viewer_on_connect = cleaned == "viewer"
        logger.info("Default client join policy set to %s by admin", cleaned)
        self._on_notify()
        return cleaned

    def is_ip_lock_allowed(self, client_ip: str) -> bool:
        """Return True when *client_ip* is allowed under the current IP-lock state."""
        if self._is_local_host(client_ip):
            return True
        with self._ip_lock:
            self._prune_expired_locked()
            if client_ip in self._banned_ips:
                return False
            if not self._config.lock_ip or self.authorized_ip is None:
                return True
            return client_ip == self.authorized_ip

    def set_lock_ip(self, locked: bool) -> bool:
        evict_ips: list[str] = []
        with self._ip_lock, self._admin_policy._admin_lock:
            self._config.lock_ip = bool(locked)
            if not locked:
                self.authorized_ip = None
                self._authorized_client_cookie = None
                self._authorized_mac = ""
            else:
                if (
                    self.authorized_ip is None
                    and self._admin_policy.admin_ip
                    and not self._is_local_host(self._admin_policy.admin_ip)
                ):
                    self.authorized_ip = self._admin_policy.admin_ip
                    self._authorized_client_cookie = self._ip_to_cookie.get(self.authorized_ip)
                    self._authorized_mac = self._admin_mac
                if self.authorized_ip is not None:
                    evict_ips = [
                        ip
                        for ip in self._admitted_ips
                        if ip != self.authorized_ip and not self._is_local_host(ip)
                    ]
        for ip in evict_ips:
            self._presence.drop_ws_for_ip(ip)
            self._presence.drop_sse_for_ip(ip)
        logger.info("IP lock %s by admin", "enabled" if locked else "disabled (multi-device)")
        self._on_notify()
        return bool(locked)

    def release_ip_lock(self, *, disable_lock: bool = True) -> str | None:
        with self._ip_lock:
            prev = self.authorized_ip
            was_locked = bool(self._config.lock_ip)
            self.authorized_ip = None
            self._authorized_client_cookie = None
            self._authorized_mac = ""
            if disable_lock:
                self._config.lock_ip = False
        if prev or (disable_lock and was_locked):
            logger.info(
                "Released IP lock (was %s; multi-device %s)",
                prev or "unlocked",
                "enabled" if disable_lock else "unchanged",
            )
            self._on_notify()
        return prev

    def trust_client(self, *, mac: str = "", ip: str = "", trusted: bool, label: str = "") -> None:
        if self.trust_store is None:
            raise ValueError("Trust store is disabled on this server.")
        resolved_mac = mac.strip()
        target_ip = ip.strip()
        if not resolved_mac and target_ip:
            resolved_mac = self._client_resolver.resolve_mac_quick(target_ip) or ""
        if not resolved_mac:
            raise ValueError("MAC address is not available for this device yet.")

        resolved_label = label.strip()
        clients = self._client_resolver.snapshot_all()
        if trusted:
            if not resolved_label:
                for item in clients:
                    item_mac = str(item.get("mac") or "").lower()
                    if item_mac == resolved_mac.lower() or (
                        target_ip and str(item.get("ip", "")) == target_ip
                    ):
                        resolved_label = str(
                            item.get("hostname") or item.get("device") or item.get("ip") or ""
                        )
                        break
            entry = self.trust_store.trust(resolved_mac, label=resolved_label)
            norm_mac = entry.mac
            with self._ip_lock:
                for item in clients:
                    c_ip = str(item.get("ip", ""))
                    c_mac = str(item.get("mac") or "").lower()
                    if c_ip and (c_mac == norm_mac or (target_ip and c_ip == target_ip)):
                        self._muted_ips.discard(c_ip)
                        self._viewer_ips.discard(c_ip)
                        self._unmuted_ips.add(c_ip)
            logger.info(
                "Trusted MAC %s (%s) by admin", norm_mac, resolved_label or target_ip or "device"
            )
        else:
            norm_mac = normalize_mac(resolved_mac)
            self.trust_store.untrust(norm_mac)
            current_admin = self._admin_policy.get_admin_ip()
            with self._ip_lock:
                matching_ips = {
                    str(item.get("ip", ""))
                    for item in clients
                    if str(item.get("ip", ""))
                    and (
                        str(item.get("mac") or "").lower() == norm_mac
                        or (target_ip and str(item.get("ip", "")) == target_ip)
                    )
                }
                if target_ip:
                    matching_ips.add(target_ip)
                for c_ip in matching_ips:
                    self._unmuted_ips.discard(c_ip)
                    if not self._is_local_host(c_ip) and c_ip != current_admin:
                        if self.join_policy == "muted":
                            self._muted_ips.add(c_ip)
                        elif self.join_policy == "viewer" or self.auto_viewer_on_connect:
                            self._viewer_ips.add(c_ip)
            logger.info("Untrusted MAC %s by admin", norm_mac)
        self._on_notify()

    def validate_admin_transfer_target(self, target_ip: str) -> str:
        if self._config.admin_mode != "first":
            raise ValueError("Admin transfer is only available in automatic first-join mode.")
        ip = target_ip.strip()
        if not ip or self._is_local_host(ip):
            raise ValueError("Admin role can only be transferred to a connected remote client IP.")
        is_left, is_live = self._presence.is_ip_left_or_unknown(ip)
        if is_left or (not is_live and not self._client_resolver.has_client(ip)):
            raise ValueError("Cannot transfer Admin role: client is not connected.")
        with self._ip_lock:
            if ip in self._banned_ips:
                raise ValueError("Unban the client before transferring Admin role.")
        return ip

    def transfer_admin(self, target_ip: str) -> None:
        ip = self.validate_admin_transfer_target(target_ip)
        target_mac = self._normalize_roam_mac(self._client_resolver.resolve_mac_quick(ip))
        with self._ip_lock, self._admin_policy._admin_lock:
            self._muted_ips.discard(ip)
            self._mute_until.pop(ip, None)
            self._viewer_ips.discard(ip)
            self._moderator_ips.discard(ip)
            self._unmuted_ips.discard(ip)
            prev = self._admin_policy.admin_ip
            self._admin_policy.admin_ip = ip
            self._admin_client_cookie = self._ip_to_cookie.get(ip)
            self._admin_mac = target_mac
        logger.info("Admin role transferred from %s to %s", prev or "none", ip)
        self._on_notify()

    def prune_expired(self) -> bool:
        """Expire elapsed temporary mutes/bans and notify subscribers if any changed."""
        with self._ip_lock:
            changed = self._prune_expired_locked()
        if changed:
            self._on_notify()
        return changed

    def get_mute_remaining_seconds(self, client_ip: str) -> int:
        """Return remaining temporary mute duration in seconds for *client_ip* (0 if permanent/unmuted)."""
        now = float(self._clock())
        with self._ip_lock:
            changed = self._prune_expired_locked()
            until = self._mute_until.get(client_ip, 0.0)
            rem = max(1, int(until - now + 0.99)) if until > now else 0
        if changed:
            self._on_notify()
        return rem

    def has_muted_clients(self) -> bool:
        with self._ip_lock:
            return bool(self.clients_muted or self._muted_ips or self._viewer_ips)

    def snapshot_viewer_settings(self) -> tuple[set[str], bool, int]:
        with self._ip_lock:
            return set(self._viewer_ips), self.auto_viewer_on_connect, self.max_clients

    def snapshot_role_and_timers(
        self,
    ) -> tuple[set[str], set[str], dict[str, int], dict[str, int], bool]:
        """Return ``(moderator_ips, viewer_ips, mute_rem_s, ban_rem_s, mod_delegated)``."""
        now = float(self._clock())
        with self._ip_lock:
            self._prune_expired_locked()
            mute_rem = {
                ip: max(1, int(until - now + 0.99))
                for ip, until in self._mute_until.items()
                if until > now
            }
            ban_rem = {
                ip: max(1, int(until - now + 0.99))
                for ip, until in self._ban_until.items()
                if until > now
            }
            return (
                set(self._moderator_ips),
                set(self._viewer_ips),
                mute_rem,
                ban_rem,
                self.moderator_can_moderate_clients,
            )

    def snapshot_moderation(
        self,
    ) -> tuple[set[str], set[str], set[str], bool, str, bool, str | None]:
        with self._ip_lock:
            self._prune_expired_locked()
            return (
                set(self._banned_ips),
                set(self._muted_ips),
                set(self._unmuted_ips),
                self.clients_muted,
                self.join_policy,
                self._config.lock_ip,
                self.authorized_ip,
            )
