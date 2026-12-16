"""Admin HTTP API GET/POST handlers delegated by ``RemoteRequestHandler``."""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING
from urllib.parse import parse_qs

from .qr import encode_qr_matrix, format_qr_svg
from .state import TransferRateLimitError

if TYPE_CHECKING:
    from .server import RemoteRequestHandler


def handle_admin_get(
    handler: RemoteRequestHandler,
    subpath: list[str],
    query: str,
    *,
    send_body: bool,
) -> bool:
    """Handle ``/api/admin/*`` GET endpoints; return True when matched."""
    state = handler.server.state

    if subpath == ["api", "admin", "state"]:
        if not handler._require_admin(send_body=send_body):
            return True
        handler._send_json(HTTPStatus.OK, state.get_admin_snapshot(), send_body=send_body)
        return True

    if subpath == ["api", "admin", "logs"]:
        if not handler._require_admin(send_body=send_body):
            return True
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
        entries, latest_seq = state.log_buffer.snapshot(since=since, min_level=level, limit=limit)
        handler._send_json(
            HTTPStatus.OK,
            {"ok": True, "entries": entries, "latest_seq": latest_seq},
            send_body=send_body,
        )
        return True

    if subpath == ["api", "admin", "invite"]:
        if not handler._require_admin(send_body=send_body):
            return True
        invite_url = state.invite_url
        if not invite_url:
            scheme = "https" if handler.server.is_tls else "http"
            host_hdr = (handler.headers.get("Host") or "").strip() or (
                f"127.0.0.1:{handler.server.server_address[1]}"
            )
            invite_url = f"{scheme}://{host_hdr}/{state.config.token}/"
        qr_svg = ""
        try:
            qr_svg = format_qr_svg(encode_qr_matrix(invite_url))
        except ValueError:
            qr_svg = ""
        handler._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "url": invite_url,
                "qr_svg": qr_svg,
                "lock_ip": state.config.lock_ip,
                "hotspot": state.hotspot_info,
            },
            send_body=send_body,
        )
        return True

    return False


def handle_admin_post(handler: RemoteRequestHandler, tail: list[str], client_ip: str) -> None:
    """Handle ``/api/admin/*`` POST endpoints."""
    state = handler.server.state

    if tail == ["login"]:
        body = handler._read_json_body()
        if body is None or not isinstance(body.get("password"), str):
            handler._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'password' must be a string"}
            )
            return
        ok, status, val = state.attempt_admin_login(client_ip, body["password"])
        if not ok:
            handler._send_json(status, {"ok": False, "error": val})
            return
        handler._send_json(
            HTTPStatus.OK,
            {"ok": True, "is_admin": True},
            extra_headers={"Set-Cookie": handler._admin_cookie_header(val)},
        )
        return

    if tail == ["logout"]:
        state.revoke_admin_session(handler.headers.get("Cookie", ""))
        handler._send_json(
            HTTPStatus.OK,
            {"ok": True},
            extra_headers={"Set-Cookie": handler._admin_cookie_header("", max_age=0)},
        )
        return

    if tail == ["transfer", "respond"]:
        body = handler._read_json_body()
        if body is None or not isinstance(body.get("accept"), bool):
            handler._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": 'Expected JSON {"accept": bool}'},
            )
            return
        password = str(body.get("password", ""))
        try:
            accepted, msg = state.respond_admin_transfer(
                client_ip,
                accept=body["accept"],
                password=password,
            )
        except TransferRateLimitError as exc:
            handler._send_json(HTTPStatus.TOO_MANY_REQUESTS, {"ok": False, "error": str(exc)})
            return
        except PermissionError as exc:
            handler._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": str(exc)})
            return
        except ValueError as exc:
            handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        handler._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "accepted": accepted,
                "is_admin": state.is_admin_request(client_ip, handler.headers.get("Cookie", "")),
                "message": msg,
            },
        )
        return

    if not handler._require_admin():
        return

    if tail == ["logs", "clear"]:
        cleared = state.log_buffer.clear()
        handler._send_json(HTTPStatus.OK, {"ok": True, "cleared": cleared})
        return

    if tail == ["shutdown"]:
        handler._send_json(HTTPStatus.OK, {"ok": True, "stopping": True})
        state.request_shutdown()
        return

    if tail == ["ip-lock", "release"]:
        prev = state.release_ip_lock()
        handler._send_json(
            HTTPStatus.OK,
            {"ok": True, "released": prev, "state": state.get_admin_snapshot()},
        )
        return

    if tail == ["ip-lock"]:
        body = handler._read_json_body()
        if body is None or not isinstance(body.get("lock_ip"), bool):
            handler._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": 'Expected JSON {"lock_ip": bool}'},
            )
            return
        locked = state.set_lock_ip(body["lock_ip"])
        handler._send_json(
            HTTPStatus.OK,
            {"ok": True, "lock_ip": locked, "state": state.get_admin_snapshot()},
        )
        return

    if tail == ["policy"]:
        body = handler._read_json_body()
        if body is None or not isinstance(body.get("policy"), str):
            handler._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": 'Expected JSON {"policy": "allow|muted|reject"}'},
            )
            return
        try:
            updated_policy = state.set_join_policy(body["policy"])
        except ValueError as exc:
            handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        handler._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "join_policy": updated_policy,
                "state": state.get_admin_snapshot(),
            },
        )
        return

    if tail == ["profile"]:
        body = handler._read_json_body()
        if body is None or not isinstance(body.get("profile"), str):
            handler._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": 'Expected JSON {"profile": str}'},
            )
            return
        try:
            updated_profile = state.set_profile(body["profile"])
        except ValueError as exc:
            handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        handler._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "profile": updated_profile,
                "state": state.get_admin_snapshot(),
            },
        )
        return

    if tail == ["trust"]:
        body = handler._read_json_body()
        if body is None or not isinstance(body.get("trusted"), bool):
            handler._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": 'Expected JSON {"trusted": bool, ...}'},
            )
            return
        raw_mac = body.get("mac", "")
        raw_ip = body.get("ip", "")
        raw_label = body.get("label", "")
        if not isinstance(raw_mac, str) or not isinstance(raw_ip, str) or not isinstance(raw_label, str):
            handler._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "'mac', 'ip', and 'label' must be strings"},
            )
            return
        try:
            snap = state.trust_client(
                mac=raw_mac,
                ip=raw_ip,
                trusted=body["trusted"],
                label=raw_label,
            )
        except ValueError as exc:
            handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        handler._send_json(HTTPStatus.OK, {"ok": True, "state": snap})
        return

    if tail == ["transfer", "request"]:
        body = handler._read_json_body()
        if body is None or not isinstance(body.get("ip"), str):
            handler._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'Expected JSON {"ip": str}'}
            )
            return
        try:
            pending = state.request_admin_transfer(body["ip"], from_ip=client_ip)
        except ValueError as exc:
            handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        handler._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "pending_transfer": pending,
                "state": state.get_admin_snapshot(),
            },
        )
        return

    if tail == ["transfer", "cancel"]:
        state.cancel_admin_transfer()
        handler._send_json(
            HTTPStatus.OK,
            {"ok": True, "state": state.get_admin_snapshot()},
        )
        return

    if tail == ["transfer"]:
        body = handler._read_json_body()
        if body is None or not isinstance(body.get("ip"), str):
            handler._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'Expected JSON {"ip": str}'}
            )
            return
        try:
            state.transfer_admin(body["ip"])
        except ValueError as exc:
            handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        caller_is_admin = state.is_admin_request(
            handler.client_address[0], handler.headers.get("Cookie", "")
        )
        handler._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "caller_is_admin": caller_is_admin,
                "state": state.get_admin_snapshot(),
            },
        )
        return

    if tail == ["clients", "mute-all"]:
        body = handler._read_json_body()
        if body is None or not isinstance(body.get("muted"), bool):
            handler._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": 'Expected JSON {"muted": bool}'},
            )
            return
        state.set_all_clients_muted(body["muted"])
        handler._send_json(
            HTTPStatus.OK,
            {"ok": True, "state": state.get_admin_snapshot()},
        )
        return

    if tail in (["clients", "ban"], ["clients", "mute"]):
        action_kind = tail[1]
        body = handler._read_json_body()
        field_name = "banned" if action_kind == "ban" else "muted"
        if (
            body is None
            or not isinstance(body.get("ip"), str)
            or not isinstance(body.get(field_name), bool)
        ):
            handler._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": f'Expected JSON {{"ip": str, "{field_name}": bool}}'},
            )
            return
        try:
            if action_kind == "ban":
                state.set_client_banned(body["ip"], body[field_name])
            else:
                state.set_client_muted(body["ip"], body[field_name])
        except ValueError as exc:
            handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        handler._send_json(
            HTTPStatus.OK,
            {"ok": True, "state": state.get_admin_snapshot()},
        )
        return

    handler._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown admin endpoint"})
