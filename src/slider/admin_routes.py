"""Admin HTTP API GET/POST handlers delegated by ``RemoteRequestHandler``."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime
from http import HTTPStatus
from typing import TYPE_CHECKING, Any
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
            before = int(qs.get("before", ["0"])[0])
        except ValueError:
            before = 0
        try:
            limit = int(qs.get("limit", ["250"])[0])
        except ValueError:
            limit = 250
        from_start = qs.get("from_start", ["0"])[0].strip().lower() in ("1", "true", "yes")
        level = qs.get("level", ["ALL"])[0]
        query_text = qs.get("q", [""])[0]
        page = state.log_buffer.snapshot_page(
            since=since,
            before=before,
            from_start=from_start,
            min_level=level,
            query=query_text,
            limit=limit,
        )
        handler._send_json(
            HTTPStatus.OK,
            {"ok": True, **page},
            send_body=send_body,
        )
        return True

    if subpath == ["api", "admin", "logs", "export"]:
        if not handler._require_admin(send_body=send_body):
            return True
        qs = parse_qs(query)
        level = qs.get("level", ["ALL"])[0]
        query_text = qs.get("q", [""])[0]
        stamp = datetime.now().strftime("%Y-%m-%d-%H%M")

        def _stream_log_chunks() -> Iterator[bytes]:
            cursor = 0
            while True:
                page = state.log_buffer.snapshot_page(
                    since=cursor,
                    from_start=True,
                    min_level=level,
                    query=query_text,
                    limit=400,
                )
                entries = page["entries"]
                if not entries:
                    break
                lines = [
                    f"{e.get('ts', '')} [{e.get('level', 'INFO')}] "
                    f"{f'{mod}: ' if (mod := e.get('logger')) else ''}{e.get('message', '')}\n"
                    for e in entries
                ]
                yield "".join(lines).encode("utf-8")
                cursor = int(entries[-1]["seq"])
                if not page["has_newer"]:
                    break

        handler._send_chunked_text_stream(
            _stream_log_chunks(),
            content_disposition=f'attachment; filename="slider-{stamp}.log"',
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


def _parse_json_fields(
    handler: RemoteRequestHandler,
    required: dict[str, type],
    *,
    error_hint: str,
    optional: dict[str, type] | None = None,
) -> dict[str, Any] | None:
    """Read a JSON object body and verify expected field types cleanly."""
    body = handler._read_json_body()
    if body is None:
        handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": error_hint})
        return None
    for key, expected_type in required.items():
        val = body.get(key)
        if expected_type is bool:
            valid = isinstance(val, bool)
        elif expected_type is int:
            valid = isinstance(val, int) and not isinstance(val, bool)
        else:
            valid = isinstance(val, expected_type)
        if not valid:
            handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": error_hint})
            return None
    if optional:
        for key, expected_type in optional.items():
            if key in body and body[key] is not None and not isinstance(body[key], expected_type):
                handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": error_hint})
                return None
    return body


def _send_admin_mutation(
    handler: RemoteRequestHandler,
    fn: Callable[[], dict[str, Any] | None],
) -> None:
    """Execute a validated admin state mutation, mapping ``ValueError`` to HTTP 400."""
    try:
        extra = fn()
    except ValueError as exc:
        handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        return
    payload: dict[str, Any] = {"ok": True}
    if extra:
        payload.update(extra)
    payload["state"] = handler.server.state.get_admin_snapshot()
    handler._send_json(HTTPStatus.OK, payload)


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
        body = _parse_json_fields(
            handler, {"lock_ip": bool}, error_hint='Expected JSON {"lock_ip": bool}'
        )
        if body is not None:
            lock_val = bool(body["lock_ip"])
            _send_admin_mutation(handler, lambda: {"lock_ip": state.set_lock_ip(lock_val)})
        return

    if tail == ["policy"]:
        body = _parse_json_fields(
            handler,
            {"policy": str},
            error_hint='Expected JSON {"policy": "allow|muted|reject"}',
        )
        if body is not None:
            policy_val = str(body["policy"])
            _send_admin_mutation(handler, lambda: {"join_policy": state.set_join_policy(policy_val)})
        return

    if tail == ["mode"]:
        body = _parse_json_fields(handler, {"mode": str}, error_hint='Expected JSON {"mode": str}')
        if body is not None:
            mode_val = str(body["mode"])
            _send_admin_mutation(handler, lambda: {"mode": state.set_mode(mode_val)})
        return

    if tail == ["trust"]:
        body = _parse_json_fields(
            handler,
            {"trusted": bool},
            optional={"mac": str, "ip": str, "label": str},
            error_hint='Expected JSON {"trusted": bool, ...}',
        )
        if body is not None:
            raw_mac = str(body.get("mac") or "")
            raw_ip = str(body.get("ip") or "")
            raw_label = str(body.get("label") or "")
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
        body = _parse_json_fields(handler, {"ip": str}, error_hint='Expected JSON {"ip": str}')
        if body is not None:
            target_ip = str(body["ip"])
            _send_admin_mutation(
                handler,
                lambda: {"pending_transfer": state.request_admin_transfer(target_ip, from_ip=client_ip)},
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
        body = _parse_json_fields(handler, {"ip": str}, error_hint='Expected JSON {"ip": str}')
        if body is not None:
            target_ip = str(body["ip"])

            def _do_transfer() -> dict[str, Any]:
                state.transfer_admin(target_ip)
                return {
                    "caller_is_admin": state.is_admin_request(
                        handler.client_address[0], handler.headers.get("Cookie", "")
                    )
                }

            _send_admin_mutation(handler, _do_transfer)
        return

    if tail == ["clients", "mute-all"]:
        body = _parse_json_fields(handler, {"muted": bool}, error_hint='Expected JSON {"muted": bool}')
        if body is not None:
            muted_val = bool(body["muted"])
            _send_admin_mutation(handler, lambda: state.set_all_clients_muted(muted_val))
        return

    if tail in (["clients", "ban"], ["clients", "mute"]):
        action_kind = tail[1]
        field_name = "banned" if action_kind == "ban" else "muted"
        body = _parse_json_fields(
            handler,
            {"ip": str, field_name: bool},
            error_hint=f'Expected JSON {{"ip": str, "{field_name}": bool}}',
        )
        if body is not None:
            target_ip = str(body["ip"])
            flag_val = bool(body[field_name])
            _send_admin_mutation(
                handler,
                (lambda: state.set_client_banned(target_ip, flag_val))
                if action_kind == "ban"
                else (lambda: state.set_client_muted(target_ip, flag_val)),
            )
        return

    handler._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown admin endpoint"})
