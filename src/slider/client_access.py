"""Client admission, IP-lock roaming, moderation (mute/ban), and MAC trust manager."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
import logging
import secrets
import threading

from ._security import const_eq, extract_cookie_value
from .admin_policy import AdminAuthPolicy
from .client_info import ClientResolver
from .config import VALID_JOIN_POLICIES, RemoteConfig
from .network import is_local_host_ip, is_loopback_host
from .presence import PresenceHub
from .trust_store import TrustStore, normalize_mac

logger = logging.getLogger(__name__)

MAX_ADMITTED_IPS = 512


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

        self._ip_lock = threading.Lock()
        self.authorized_ip: str | None = initial_authorized_ip
        self.join_policy: str = config.join_policy
        self.auto_viewer_on_connect: bool = bool(
            config.auto_viewer_on_connect or config.join_policy == "viewer"
        )
        self.max_clients: int = int(config.max_clients)
        self.clients_muted: bool = False
        self._admitted_ips: OrderedDict[str, None] = OrderedDict()
        self._client_cookies: OrderedDict[str, str] = OrderedDict()
        self._ip_to_cookie: dict[str, str] = {}
        self._banned_client_cookies: OrderedDict[str, str] = OrderedDict()
        self._authorized_client_cookie: str | None = None
        self._authorized_mac: str = ""
        self._admin_client_cookie: str | None = None
        self._admin_mac: str = ""
        self._banned_ips: set[str] = set()
        self._muted_ips: set[str] = set()
        self._unmuted_ips: set[str] = set()
        self._viewer_ips: set[str] = set()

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
        tok = existing_cookie or self._ip_to_cookie.get(client_ip)
        if not tok:
            tok = secrets.token_urlsafe(24)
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

        if roamed_from_ip in self._muted_ips:
            self._muted_ips.add(client_ip)
        if roamed_from_ip in self._unmuted_ips:
            self._unmuted_ips.add(client_ip)
        if roamed_from_ip in self._viewer_ips:
            self._viewer_ips.add(client_ip)

        migrated_lock = False
        if matches_auth_cookie or matches_auth_mac or self.authorized_ip == roamed_from_ip:
            self.authorized_ip = client_ip
            if candidate_mac:
                self._authorized_mac = candidate_mac
            migrated_lock = True

        # Admin role migration requires the HttpOnly session cookie (never MAC-only).
        migrated_admin = False
        if (
            matched_cookie is not None
            and self._config.admin_mode == "first"
            and (matches_admin_cookie or self._admin_policy.admin_ip == roamed_from_ip)
        ):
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
        self, client_ip: str, *, newly_locked: bool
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

    def _admit_locked(
        self,
        client_ip: str,
        *,
        is_host_client: bool,
        incoming_cookie: str,
        candidate_mac: str,
        trusted: bool,
    ) -> tuple[bool, bool, bool, bool, bool, str | None, str, bool, bool]:
        if client_ip in self._banned_ips or (
            incoming_cookie and self._is_cookie_banned_locked(incoming_cookie)
        ):
            return False, False, False, False, False, None, "", False, False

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
                client_ip, newly_locked=newly_locked
            )
            if not ok:
                return False, False, False, False, False, None, "", False, False

        self._admitted_ips[client_ip] = None
        self._admitted_ips.move_to_end(client_ip)
        while len(self._admitted_ips) > MAX_ADMITTED_IPS:
            self._admitted_ips.popitem(last=False)

        assigned_admin = False
        if can_claim_first_admin:
            self._admin_policy.admin_ip = client_ip
            self._muted_ips.discard(client_ip)
            assigned_admin = True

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

    def authorize(
        self,
        token_segment: str,
        client_ip: str,
        *,
        user_agent: str = "",
        ctl_header: str = "",
        cookie_header: str = "",
    ) -> bool:
        """Verify URL token, ban list, join policy, IP lock, roaming session, and first-admin role."""
        if not token_segment or not const_eq(token_segment, self._config.token):
            return False

        if (
            is_loopback_host(client_ip)
            and ctl_header
            and self._ctl_secret
            and const_eq(ctl_header.strip(), self._ctl_secret)
        ):
            return True

        is_host_client = self._is_local_host(client_ip)
        incoming_cookie = "" if is_host_client else extract_cookie_value(cookie_header, "slider_client")
        with self._ip_lock:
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
            )
            if not allowed:
                return False

        if roamed_from_ip is not None:
            self._client_resolver.transfer_display_name(roamed_from_ip, client_ip)
            self._presence.drop_ws_for_ip(roamed_from_ip)
            self._presence.drop_sse_for_ip(roamed_from_ip)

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

    def is_admin_request(self, client_ip: str, cookie_header: str = "", ctl_header: str = "") -> bool:
        with self._ip_lock:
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

    def is_client_viewer(self, client_ip: str, cookie_header: str = "") -> bool:
        """Return True when *client_ip* is assigned the read-only Viewer role."""
        if self._is_local_host(client_ip) or self.is_admin_request(client_ip, cookie_header):
            return False
        with self._ip_lock:
            return client_ip in self._viewer_ips

    def get_client_role(self, client_ip: str, cookie_header: str = "") -> str:
        """Return ``'host'``, ``'admin'``, ``'viewer'``, or ``'client'``."""
        if self._is_local_host(client_ip):
            return "host"
        if self.is_admin_request(client_ip, cookie_header):
            return "admin"
        with self._ip_lock:
            if client_ip in self._viewer_ips:
                return "viewer"
        return "client"

    def is_client_muted(self, client_ip: str, cookie_header: str = "") -> bool:
        with self._ip_lock:
            individually_muted = client_ip in self._muted_ips
            is_viewer = client_ip in self._viewer_ips
            all_muted = self.clients_muted
            explicitly_unmuted = client_ip in self._unmuted_ips
        if individually_muted:
            return True
        if is_viewer:
            return not self.is_admin_request(client_ip, cookie_header)
        if not all_muted or explicitly_unmuted:
            return False
        return not self.is_admin_request(client_ip, cookie_header)

    def set_client_viewer(self, target_ip: str, is_viewer: bool) -> None:
        """Toggle the read-only Viewer role for *target_ip*."""
        ip = (
            self._validate_target_client(target_ip, verb="set viewer role on")
            if is_viewer
            else target_ip.strip()
        )
        if not ip:
            raise ValueError("Target client IP is required.")
        with self._ip_lock:
            if is_viewer:
                self._viewer_ips.add(ip)
                self._unmuted_ips.discard(ip)
            else:
                self._viewer_ips.discard(ip)
        logger.info("Client %s role set to %s by admin", ip, "viewer" if is_viewer else "member")
        self._on_notify()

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

    def kick_client(self, target_ip: str) -> None:
        """Disconnect *target_ip* and revoke its session without permanently banning it."""
        ip = self._validate_target_client(target_ip, verb="kick")
        with self._ip_lock:
            self._admitted_ips.pop(ip, None)
            self._viewer_ips.discard(ip)
            self._muted_ips.discard(ip)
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
        logger.warning("Client %s kicked by admin", ip)
        self._on_notify()

    def _validate_target_client(self, target_ip: str, *, verb: str) -> str:
        ip = target_ip.strip()
        if not ip:
            raise ValueError("Target client IP is required.")
        if self._is_local_host(ip):
            raise ValueError(f"Cannot {verb} the host address.")
        current_admin = self._admin_policy.get_admin_ip()
        if current_admin is not None and ip == current_admin:
            raise ValueError(f"Cannot {verb} the active Admin device.")
        return ip

    def set_client_banned(self, target_ip: str, banned: bool) -> None:
        ip = self._validate_target_client(target_ip, verb="ban") if banned else target_ip.strip()
        if not ip:
            raise ValueError("Target client IP is required.")
        with self._ip_lock:
            if banned:
                self._banned_ips.add(ip)
                self._admitted_ips.pop(ip, None)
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
                stale_cookies = [
                    tok for tok, owner_ip in self._banned_client_cookies.items() if owner_ip == ip
                ]
                for tok in stale_cookies:
                    self._banned_client_cookies.pop(tok, None)
        if banned:
            self._presence.drop_ws_for_ip(ip)
            self._presence.drop_sse_for_ip(ip)
            self._admin_policy.cancel_transfer_for_ip(ip, reason="banned")
        logger.warning("Client %s %s by admin", ip, "banned" if banned else "unbanned")
        self._on_notify()

    def set_client_muted(self, target_ip: str, muted: bool) -> None:
        ip = self._validate_target_client(target_ip, verb="mute") if muted else target_ip.strip()
        if not ip:
            raise ValueError("Target client IP is required.")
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
        logger.info("Client %s %s by admin", ip, "muted" if muted else "unmuted")
        self._on_notify()

    def set_all_clients_muted(self, muted: bool) -> None:
        with self._ip_lock:
            self.clients_muted = muted
            self._muted_ips.clear()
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

    def release_ip_lock(self) -> str | None:
        with self._ip_lock:
            prev = self.authorized_ip
            self.authorized_ip = None
            self._authorized_client_cookie = None
            self._authorized_mac = ""
        if prev:
            logger.info("Released IP lock (was %s)", prev)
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
            self._viewer_ips.discard(ip)
            self._unmuted_ips.discard(ip)
            prev = self._admin_policy.admin_ip
            self._admin_policy.admin_ip = ip
            self._admin_client_cookie = self._ip_to_cookie.get(ip)
            self._admin_mac = target_mac
        logger.info("Admin role transferred from %s to %s", prev or "none", ip)
        self._on_notify()

    def has_muted_clients(self) -> bool:
        with self._ip_lock:
            return bool(self.clients_muted or self._muted_ips or self._viewer_ips)

    def snapshot_viewer_settings(self) -> tuple[set[str], bool, int]:
        with self._ip_lock:
            return set(self._viewer_ips), self.auto_viewer_on_connect, self.max_clients

    def snapshot_moderation(
        self,
    ) -> tuple[set[str], set[str], set[str], bool, str, bool, str | None]:
        with self._ip_lock:
            return (
                set(self._banned_ips),
                set(self._muted_ips),
                set(self._unmuted_ips),
                self.clients_muted,
                self.join_policy,
                self._config.lock_ip,
                self.authorized_ip,
            )
