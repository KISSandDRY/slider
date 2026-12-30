"""Admin HTTP API GET/POST handlers delegated by ``RemoteRequestHandler``."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime
from http import HTTPStatus
import math
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs

from .network import is_local_host_ip
from .qr import encode_qr_matrix, format_qr_svg
from .state import TransferRateLimitError

if TYPE_CHECKING:
    from .server import RemoteRequestHandler


def _get_admin_report_export(handler: RemoteRequestHandler, query: str, *, send_body: bool) -> None:
    qs = parse_qs(query)
    fmt = qs.get("format", ["md"])[0].strip().lower()
    scope = qs.get("scope", ["combined"])[0].strip().lower()
    redact_raw = qs.get("redact", ["1"])[0].strip().lower()
    redact_pii = redact_raw not in ("0", "false", "no", "off")
    try:
        raw_bytes, mime, ext = handler.server.state.export_session_report(
            fmt=fmt, scope=scope, redact_pii=redact_pii
        )
    except ValueError as exc:
        handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)}, send_body=send_body)
        return
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M")
    suffix = f"-{scope}" if scope != "combined" else ""
    handler._send_bytes(
        HTTPStatus.OK,
        raw_bytes,
        mime,
        send_body=send_body,
        extra_headers={
            "Content-Disposition": f'attachment; filename="slider-report{suffix}-{stamp}.{ext}"'
        },
    )


def _get_admin_invite(handler: RemoteRequestHandler, query: str, *, send_body: bool) -> None:
    state = handler.server.state
    invite_url = state.invite_url
    if not invite_url:
        scheme = "https" if handler.server.is_tls else "http"
        host_hdr = (handler.headers.get("Host") or "").strip() or (
            f"127.0.0.1:{handler.server.server_address[1]}"
        )
        invite_url = f"{scheme}://{host_hdr}/{state.config.token}/"
    base_url = invite_url.rstrip("/")
    presets = {
        "presenter": f"{base_url}/",
        "qa": f"{base_url}/qa",
        "confidence": f"{base_url}/confidence",
        "captions": f"{base_url}/captions",
    }
    codes = state.get_role_invite_codes()
    role_links = {
        "admin": f"{base_url}/join/{codes['admin']}" if "admin" in codes else f"{base_url}/admin",
        "presenter": f"{base_url}/join/{codes['presenter']}",
        "moderator": f"{base_url}/join/{codes['moderator']}",
        "viewer": f"{base_url}/join/{codes['viewer']}",
    }
    qs = parse_qs(query)
    req_preset = qs.get("preset", [""])[0].strip().lower()
    req_role = qs.get("role", [""])[0].strip().lower()
    selected_url = invite_url
    if req_role in role_links:
        selected_url = role_links[req_role]
    elif req_preset in presets:
        selected_url = presets[req_preset]
    qr_svg = ""
    try:
        qr_svg = format_qr_svg(encode_qr_matrix(selected_url))
    except ValueError:
        qr_svg = ""
    current_admin_ip, _admin_sessions, _outcome = state.admin_policy.snapshot_stats()
    handler._send_json(
        HTTPStatus.OK,
        {
            "ok": True,
            "url": selected_url,
            "base_url": invite_url,
            "presets": presets,
            "role_links": role_links,
            "mdns_url": state.mdns_url,
            "tls_sha256": state.tls_sha256,
            "is_tls": bool(handler.server.is_tls),
            "qr_svg": qr_svg,
            "lock_ip": state.config.lock_ip,
            "admin_claimed": bool(current_admin_ip),
            "admin_ip": current_admin_ip or "",
        },
        send_body=send_body,
    )


def _get_admin_logs(handler: RemoteRequestHandler, query: str, *, send_body: bool) -> None:
    qs = parse_qs(query)

    def _qs_int(key: str, default: int) -> int:
        try:
            return int(qs.get(key, [str(default)])[0])
        except ValueError:
            return default

    from_start = qs.get("from_start", ["0"])[0].strip().lower() in ("1", "true", "yes")
    fuzzy = qs.get("search_mode", ["regular"])[0].strip().lower() == "fuzzy"
    page = handler.server.state.log_buffer.snapshot_page(
        since=_qs_int("since", 0),
        before=_qs_int("before", 0),
        from_start=from_start,
        min_level=qs.get("level", ["ALL"])[0],
        query=qs.get("q", [""])[0],
        fuzzy=fuzzy,
        limit=_qs_int("limit", 250),
    )
    handler._send_json(HTTPStatus.OK, {"ok": True, **page}, send_body=send_body)


def _get_admin_logs_export(handler: RemoteRequestHandler, query: str, *, send_body: bool) -> None:
    state = handler.server.state
    qs = parse_qs(query)
    level = qs.get("level", ["ALL"])[0]
    query_text = qs.get("q", [""])[0]
    fuzzy = qs.get("search_mode", ["regular"])[0].strip().lower() == "fuzzy"
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M")

    def _stream_log_chunks() -> Iterator[bytes]:
        batch: list[str] = []
        for entry in state.log_buffer.iter_entries(min_level=level, query=query_text, fuzzy=fuzzy):
            mod = entry.get("logger")
            batch.append(
                f"{entry.get('ts', '')} [{entry.get('level', 'INFO')}] "
                f"{f'{mod}: ' if mod else ''}{entry.get('message', '')}\n"
            )
            if len(batch) >= 400:
                yield "".join(batch).encode("utf-8")
                batch.clear()
        if batch:
            yield "".join(batch).encode("utf-8")

    handler._send_chunked_text_stream(
        _stream_log_chunks(),
        content_disposition=f'attachment; filename="slider-{stamp}.log"',
        send_body=send_body,
    )


def handle_admin_get(
    handler: RemoteRequestHandler,
    subpath: list[str],
    query: str,
    *,
    send_body: bool,
) -> bool:
    """Handle ``/api/admin/*`` GET endpoints; return True when matched."""
    state = handler.server.state
    if len(subpath) < 3 or subpath[0] != "api" or subpath[1] != "admin":
        return False

    if not handler._require_admin(send_body=send_body):
        return True

    tail = tuple(subpath[2:])
    if tail == ("state",):
        handler._send_json(
            HTTPStatus.OK,
            state.get_admin_snapshot(caller_ip=handler.client_address[0]),
            send_body=send_body,
        )
    elif tail == ("logs",):
        _get_admin_logs(handler, query, send_body=send_body)
    elif tail == ("logs", "export"):
        _get_admin_logs_export(handler, query, send_body=send_body)
    elif tail == ("telemetry",):
        handler._send_json(
            HTTPStatus.OK,
            {"ok": True, "telemetry": state.get_telemetry_snapshot()},
            send_body=send_body,
        )
    elif tail == ("privacy",):
        handler._send_json(
            HTTPStatus.OK,
            {"ok": True, "privacy_guard": state.privacy_guard.status_dict()},
            send_body=send_body,
        )
    elif tail == ("invite",):
        _get_admin_invite(handler, query, send_body=send_body)
    elif tail == ("invites",):
        handler._send_json(
            HTTPStatus.OK,
            {"ok": True, "invites": state.join_security.list_invites()},
            send_body=send_body,
        )
    elif tail == ("reports", "export"):
        _get_admin_report_export(handler, query, send_body=send_body)
    elif tail == ("stage", "slide-review"):
        import base64

        qs = parse_qs(query, keep_blank_values=False)
        raw_slide = (qs.get("slide") or [""])[0].strip()
        slide_arg = int(raw_slide) if raw_slide.isdigit() else None
        data = state.get_slide_review_data(slide_arg)
        thumb_bytes = data.get("thumbnail")
        thumb_b64 = (
            base64.b64encode(bytes(thumb_bytes)).decode("ascii")
            if isinstance(thumb_bytes, (bytes, bytearray)) and thumb_bytes
            else ""
        )
        handler._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "slide": data["slide"],
                "total_slides": data["total_slides"],
                "title": data["title"],
                "thumbnail_b64": thumb_b64,
                "strokes": data["strokes"],
                "annotated_slides": data["annotated_slides"],
            },
            send_body=send_body,
        )
    else:
        return False
    return True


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
    payload["state"] = handler.server.state.get_admin_snapshot(caller_ip=handler.client_address[0])
    handler._send_json(HTTPStatus.OK, payload)


def _post_login(handler: RemoteRequestHandler, client_ip: str) -> None:
    body = handler._read_json_body()
    if body is None or not isinstance(body.get("password"), str):
        handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'password' must be a string"})
        return
    ok, status, val = handler.server.state.attempt_admin_login(client_ip, body["password"])
    if not ok:
        handler._send_json(status, {"ok": False, "error": val})
        return
    handler._send_json(
        HTTPStatus.OK,
        {"ok": True, "is_admin": True},
        extra_headers={"Set-Cookie": handler._admin_cookie_header(val)},
    )


def _post_logout(handler: RemoteRequestHandler, _client_ip: str) -> None:
    handler.server.state.revoke_admin_session(handler.headers.get("Cookie", ""))
    handler._send_json(
        HTTPStatus.OK,
        {"ok": True},
        extra_headers={"Set-Cookie": handler._admin_cookie_header("", max_age=0)},
    )


def _post_transfer_respond(handler: RemoteRequestHandler, client_ip: str) -> None:
    state = handler.server.state
    body = handler._read_json_body()
    if body is None or not isinstance(body.get("accept"), bool):
        handler._send_json(
            HTTPStatus.BAD_REQUEST,
            {"ok": False, "error": 'Expected JSON {"accept": bool}'},
        )
        return
    try:
        accepted, msg = state.respond_admin_transfer(
            client_ip,
            accept=body["accept"],
            password=str(body.get("password", "")),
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


def _post_trust(handler: RemoteRequestHandler, _client_ip: str) -> None:
    body = _parse_json_fields(
        handler,
        {"trusted": bool},
        optional={"mac": str, "ip": str, "label": str},
        error_hint='Expected JSON {"trusted": bool, ...}',
    )
    if body is None:
        return
    try:
        snap = handler.server.state.trust_client(
            mac=str(body.get("mac") or ""),
            ip=str(body.get("ip") or ""),
            trusted=body["trusted"],
            label=str(body.get("label") or ""),
        )
    except ValueError as exc:
        handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        return
    handler._send_json(HTTPStatus.OK, {"ok": True, "state": snap})


def _post_transfer_direct(handler: RemoteRequestHandler, _client_ip: str) -> None:
    body = _parse_json_fields(handler, {"ip": str}, error_hint='Expected JSON {"ip": str}')
    if body is None:
        return
    state = handler.server.state
    target_ip = str(body["ip"])

    def _do_transfer() -> dict[str, Any]:
        state.transfer_admin(target_ip)
        return {
            "caller_is_admin": state.is_admin_request(
                handler.client_address[0], handler.headers.get("Cookie", "")
            )
        }

    _send_admin_mutation(handler, _do_transfer)


def _post_client_flag(
    handler: RemoteRequestHandler, action_kind: str, *, include_admin_state: bool = True
) -> None:
    field_name = "banned" if action_kind == "ban" else "muted"
    body = _parse_json_fields(
        handler,
        {"ip": str, field_name: bool},
        error_hint=f'Expected JSON {{"ip": str, "{field_name}": bool}}',
    )
    if body is None:
        return
    raw_dur = body.get("duration_s")
    duration_s: float | None = None
    if raw_dur is not None:
        if isinstance(raw_dur, bool) or not isinstance(raw_dur, int | float):
            handler._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'duration_s' must be numeric"}
            )
            return
        duration_s = float(raw_dur)
    state = handler.server.state
    target_ip = str(body["ip"])
    flag_val = bool(body[field_name])
    caller_is_host = is_local_host_ip(handler.client_address[0])
    try:
        if action_kind == "ban":
            state.set_client_banned(
                target_ip, flag_val, duration_s=duration_s, caller_is_host=caller_is_host
            )
        else:
            state.set_client_muted(
                target_ip, flag_val, duration_s=duration_s, caller_is_host=caller_is_host
            )
    except ValueError as exc:
        handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        return
    payload: dict[str, Any] = {"ok": True}
    if include_admin_state:
        payload["state"] = state.get_admin_snapshot()
    handler._send_json(HTTPStatus.OK, payload)


def _post_bool_or_str_setting(
    handler: RemoteRequestHandler,
    *,
    field: str,
    field_type: type[Any],
    error_hint: str,
    apply_fn: Callable[[Any], Any],
    result_key: str | None = None,
) -> None:
    body = _parse_json_fields(handler, {field: field_type}, error_hint=error_hint)
    if body is None:
        return
    val = body[field]
    if result_key is not None:
        _send_admin_mutation(handler, lambda: {result_key: apply_fn(val)})
    else:
        _send_admin_mutation(handler, lambda: apply_fn(val))


def _send_qa_mod_response(
    handler: RemoteRequestHandler, payload: dict[str, Any], *, is_admin: bool
) -> None:
    if is_admin:
        payload["state"] = handler.server.state.get_admin_snapshot(caller_ip=handler.client_address[0])
    handler._send_json(HTTPStatus.OK, payload)


def _post_qa_merge_or_update(
    handler: RemoteRequestHandler,
    sub_action: str,
    *,
    is_admin: bool,
    client_ip: str,
) -> None:
    state = handler.server.state
    if sub_action == "merge":
        body = _parse_json_fields(
            handler,
            {"source_id": str, "target_id": str},
            error_hint='Expected JSON {"source_id": str, "target_id": str}',
        )
        if body is None:
            return
        try:
            qa_snap = state.merge_qa_questions(
                str(body["source_id"]), str(body["target_id"]), is_admin=is_admin
            )
        except KeyError as exc:
            handler._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": str(exc)})
            return
        except ValueError as exc:
            handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        _send_qa_mod_response(handler, {"ok": True, "qa": qa_snap}, is_admin=is_admin)
        return
    body = _parse_json_fields(
        handler,
        {"id": str, "action": str},
        error_hint='Expected JSON {"id": str, "action": "approve|decline|star|unstar|answer|reopen|dismiss"}',
    )
    if body is None:
        return
    try:
        qa_snap = state.moderate_qa_question(
            str(body["id"]),
            action=str(body["action"]),
            jump_slide=bool(body.get("jump_slide", False)),
            client_ip=client_ip,
            user_agent=handler.headers.get("User-Agent", ""),
            is_admin=is_admin,
        )
    except KeyError as exc:
        handler._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": str(exc)})
        return
    except ValueError as exc:
        handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        return
    _send_qa_mod_response(handler, {"ok": True, "qa": qa_snap}, is_admin=is_admin)


def _post_qa_admin(
    handler: RemoteRequestHandler,
    sub_action: str,
    *,
    is_admin: bool = True,
    client_ip: str = "unknown",
) -> None:
    state = handler.server.state
    if sub_action in ("toggle", "moderation"):
        if not is_admin:
            handler._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Admin access required."})
            return
        apply_fn = (
            (lambda v: state.set_qa_enabled(bool(v)))
            if sub_action == "toggle"
            else (lambda v: state.set_qa_moderation(bool(v)))
        )
        _post_bool_or_str_setting(
            handler,
            field="enabled",
            field_type=bool,
            error_hint='Expected JSON {"enabled": bool}',
            apply_fn=apply_fn,
            result_key="qa",
        )
        return
    if sub_action == "anonymous":
        body = _parse_json_fields(
            handler, {"enabled": bool}, error_hint='Expected JSON {"enabled": bool}'
        )
        if body is not None:
            qa_snap = state.set_qa_anonymous_to_moderators(bool(body["enabled"]))
            _send_qa_mod_response(handler, {"ok": True, "qa": qa_snap}, is_admin=is_admin)
        return
    if sub_action in ("merge", "update"):
        _post_qa_merge_or_update(handler, sub_action, is_admin=is_admin, client_ip=client_ip)
        return
    if sub_action == "clear":
        body = handler._read_json_body() or {}
        res = state.clear_qa_questions(answered_only=bool(body.get("answered_only", False)))
        _send_qa_mod_response(handler, {"ok": True, **res}, is_admin=is_admin)
        return
    handler._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown admin Q&A endpoint"})


def _parse_optional_numeric(body: dict[str, Any], key: str) -> tuple[bool, float | None, bool]:
    """Return ``(present, value, valid)`` for an optional float/null field."""
    if key not in body:
        return False, None, True
    raw = body.get(key)
    if raw is None:
        return True, None, True
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return True, None, False
    return True, float(raw), True


def _post_rehearsal_admin(handler: RemoteRequestHandler) -> None:
    body = handler._read_json_body()
    if body is None or not isinstance(body.get("action"), str):
        handler._send_json(
            HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'Expected JSON {"action": str}'}
        )
        return
    has_target, target_val, ok_t = _parse_optional_numeric(body, "target_minutes")
    has_warn, warn_val, ok_w = _parse_optional_numeric(body, "slide_warn_seconds")
    _has_wu, wrap_val, ok_wu = _parse_optional_numeric(body, "wrap_up_seconds")
    if not (ok_t and ok_w and ok_wu):
        handler._send_json(
            HTTPStatus.BAD_REQUEST,
            {"ok": False, "error": "Timer thresholds must be numeric or null"},
        )
        return
    freeze_qa = body.get("freeze_during_qa") if isinstance(body.get("freeze_during_qa"), bool) else None
    qa_frozen = body.get("qa_frozen") if isinstance(body.get("qa_frozen"), bool) else None
    state = handler.server.state
    _send_admin_mutation(
        handler,
        lambda: {
            "rehearsal": state.control_rehearsal(
                str(body["action"]),
                target_minutes=target_val,
                has_target=has_target,
                slide_warn_seconds=warn_val,
                has_slide_warn=has_warn,
                wrap_up_seconds=wrap_val,
                freeze_during_qa=freeze_qa,
                qa_frozen=qa_frozen,
            )
        },
    )


_PUBLIC_ADMIN_POST: dict[tuple[str, ...], Callable[[RemoteRequestHandler, str], None]] = {
    ("login",): _post_login,
    ("logout",): _post_logout,
    ("transfer", "respond"): _post_transfer_respond,
}


def _post_client_paint_block(handler: RemoteRequestHandler, *, is_admin: bool) -> None:
    if not is_admin:
        handler._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Admin access required."})
        return
    body = _parse_json_fields(
        handler,
        {"ip": str, "blocked": bool},
        error_hint='Expected JSON {"ip": str, "blocked": bool}',
    )
    if body is not None:
        target_ip = str(body["ip"])
        blocked_val = bool(body["blocked"])
        caller_is_host = is_local_host_ip(handler.client_address[0])
        _send_admin_mutation(
            handler,
            lambda: {
                "blocked": handler.server.state.set_client_paint_blocked(
                    target_ip, blocked_val, caller_is_host=caller_is_host
                )
            },
        )


def _post_clients_admin(
    handler: RemoteRequestHandler, sub_action: str, *, is_admin: bool = True
) -> None:
    state = handler.server.state
    if sub_action == "mute-all":
        if not is_admin:
            handler._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Admin access required."})
            return
        _post_bool_or_str_setting(
            handler,
            field="muted",
            field_type=bool,
            error_hint='Expected JSON {"muted": bool}',
            apply_fn=lambda v: state.set_all_clients_muted(bool(v)),
        )
        return
    if sub_action in ("ban", "mute"):
        _post_client_flag(handler, sub_action, include_admin_state=is_admin)
        return
    if sub_action == "role":
        if not is_admin:
            handler._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Admin access required."})
            return
        body = _parse_json_fields(
            handler,
            {"ip": str, "role": str},
            error_hint='Expected JSON {"ip": str, "role": "moderator|presenter|viewer"}',
        )
        if body is not None:
            target_ip = str(body["ip"])
            role_val = str(body["role"])
            caller_is_host = is_local_host_ip(handler.client_address[0])
            _send_admin_mutation(
                handler,
                lambda: {
                    "role": state.set_client_role(target_ip, role_val, caller_is_host=caller_is_host)
                },
            )
        return
    if sub_action == "moderator-delegation":
        if not is_admin:
            handler._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Admin access required."})
            return
        _post_bool_or_str_setting(
            handler,
            field="enabled",
            field_type=bool,
            error_hint='Expected JSON {"enabled": bool}',
            apply_fn=lambda v: state.set_moderator_delegation(bool(v)),
            result_key="moderator_can_moderate_clients",
        )
        return
    if sub_action == "viewer":
        if not is_admin:
            handler._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Admin access required."})
            return
        body = _parse_json_fields(
            handler,
            {"ip": str, "viewer": bool},
            error_hint='Expected JSON {"ip": str, "viewer": bool}',
        )
        if body is not None:
            target_ip = str(body["ip"])
            is_viewer = bool(body["viewer"])
            caller_is_host = is_local_host_ip(handler.client_address[0])
            _send_admin_mutation(
                handler,
                lambda: state.set_client_viewer(target_ip, is_viewer, caller_is_host=caller_is_host),
            )
        return
    if sub_action == "paint-block":
        _post_client_paint_block(handler, is_admin=is_admin)
        return
    if sub_action == "kick":
        body = _parse_json_fields(handler, {"ip": str}, error_hint='Expected JSON {"ip": str}')
        if body is not None:
            target_ip = str(body["ip"])
            caller_is_host = is_local_host_ip(handler.client_address[0])
            try:
                state.kick_client(target_ip, caller_is_host=caller_is_host)
            except ValueError as exc:
                handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            payload: dict[str, Any] = {"ok": True}
            if is_admin:
                payload["state"] = state.get_admin_snapshot()
            handler._send_json(HTTPStatus.OK, payload)
        return
    handler._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown admin client endpoint"})


def _post_annotations_clear_client(
    handler: RemoteRequestHandler, _client_ip: str, *, is_admin: bool = True
) -> None:
    body = handler._read_json_body()
    if body is None:
        handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
        return
    clear_all = bool(body.get("all", False))
    target_ip = str(body.get("ip") or "")
    state = handler.server.state
    try:
        removed = state.clear_client_annotations(target_ip, clear_all=clear_all)
    except ValueError as exc:
        handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        return
    payload: dict[str, Any] = {"ok": True, "removed": removed}
    if is_admin:
        payload["state"] = state.get_admin_snapshot()
    handler._send_json(HTTPStatus.OK, payload)


def _post_live_config_route(handler: RemoteRequestHandler) -> None:
    body = handler._read_json_body()
    if not isinstance(body, dict):
        handler._send_json(HTTPStatus.BAD_REQUEST, {"error": "Expected JSON object."})
        return
    state = handler.server.state
    try:
        reload_hook = getattr(state, "on_hot_reload_requested", None)
        result = reload_hook(body) if callable(reload_hook) else state.apply_live_runtime_options(body)
    except Exception as exc:
        handler._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        return
    handler._send_json(
        HTTPStatus.OK,
        {"ok": True, "result": result, "state": state.get_admin_snapshot()},
    )


def _post_simple_admin_route(
    handler: RemoteRequestHandler, key: tuple[str, ...], client_ip: str
) -> bool:
    state = handler.server.state
    simple_settings: dict[tuple[str, ...], tuple[str, type[bool] | type[str], str, Any, str]] = {
        ("ip-lock",): (
            "lock_ip",
            bool,
            'Expected JSON {"lock_ip": bool}',
            lambda v: state.set_lock_ip(bool(v)),
            "lock_ip",
        ),
        ("policy",): (
            "policy",
            str,
            'Expected JSON {"policy": "allow|viewer|muted|reject"}',
            lambda v: state.set_join_policy(str(v)),
            "join_policy",
        ),
        ("auto-viewer",): (
            "enabled",
            bool,
            'Expected JSON {"enabled": bool}',
            lambda v: state.set_auto_viewer(bool(v)),
            "auto_viewer_on_connect",
        ),
        ("paint", "toggle"): (
            "enabled",
            bool,
            'Expected JSON {"enabled": bool}',
            lambda v: state.set_client_paint_enabled(bool(v)),
            "client_paint_enabled",
        ),
        ("clipboard", "toggle"): (
            "enabled",
            bool,
            'Expected JSON {"enabled": bool}',
            lambda v: state.set_clipboard_enabled(bool(v)),
            "clipboard_enabled",
        ),
        ("monitor",): (
            "monitor",
            str,
            'Expected JSON {"monitor": str}',
            lambda v: state.set_target_monitor(str(v)),
            "selected_monitor",
        ),
        ("reactions", "toggle"): (
            "enabled",
            bool,
            'Expected JSON {"enabled": bool}',
            lambda v: state.set_reactions_enabled(bool(v)),
            "reactions",
        ),
        ("handoff", "toggle"): (
            "enabled",
            bool,
            'Expected JSON {"enabled": bool}',
            lambda v: state.set_stage_handoff_enabled(bool(v)),
            "stage_handoff",
        ),
        ("audio", "toggle"): (
            "enabled",
            bool,
            'Expected JSON {"enabled": bool}',
            lambda v: state.set_remote_audio_enabled(bool(v)),
            "remote_audio",
        ),
        ("mdns", "toggle"): (
            "enabled",
            bool,
            'Expected JSON {"enabled": bool}',
            lambda v: state.toggle_mdns(bool(v)),
            "mdns",
        ),
        ("mode",): (
            "mode",
            str,
            'Expected JSON {"mode": str}',
            lambda v: state.set_mode(str(v)),
            "mode",
        ),
    }
    spec = simple_settings.get(key)
    if spec is not None:
        field, field_type, error_hint, apply_fn, result_key = spec
        _post_bool_or_str_setting(
            handler,
            field=field,
            field_type=field_type,
            error_hint=error_hint,
            apply_fn=apply_fn,
            result_key=result_key,
        )
        return True
    if key == ("auto-title",):
        body = _parse_json_fields(
            handler,
            {"mode": str},
            error_hint='Expected JSON {"mode": "off|deck|slide|auto|custom"}',
            optional={"title": str},
        )
        if body is None:
            return True
        mode_str = str(body["mode"])
        custom_title = body.get("title")
        title_str = str(custom_title) if isinstance(custom_title, str) else None
        _send_admin_mutation(
            handler,
            lambda: {"auto_title_mode": state.set_auto_title_mode(mode_str, custom_title=title_str)},
        )
        return True
    if key == ("logs", "clear"):
        handler._send_json(HTTPStatus.OK, {"ok": True, "cleared": state.log_buffer.clear()})
    elif key == ("shutdown",):
        enters_standby = bool(getattr(state, "shutdown_enters_standby", False))
        handler._send_json(HTTPStatus.OK, {"ok": True, "stopping": True, "standby": enters_standby})
        state.request_shutdown()
    elif key == ("ip-lock", "release"):
        prev = state.release_ip_lock()
        handler._send_json(
            HTTPStatus.OK, {"ok": True, "released": prev, "state": state.get_admin_snapshot()}
        )
    elif key == ("reset-admin",):
        prev_adm = state.reset_admin_claim()
        handler._send_json(
            HTTPStatus.OK,
            {"ok": True, "previous_admin": prev_adm, "state": state.get_admin_snapshot()},
        )
    elif key == ("config", "live"):
        _post_live_config_route(handler)
    elif key == ("preview-quality",):
        body = handler._read_json_body()
        if body is None:
            handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return True
        mode_val = body.get("mode") if isinstance(body.get("mode"), str) else None
        if mode_val is None and isinstance(body.get("auto"), bool):
            mode_val = "auto" if body["auto"] else "manual"
        raw_q = body.get("quality")
        q_val: int | None = None
        if raw_q is not None:
            if (
                isinstance(raw_q, bool)
                or not isinstance(raw_q, int | float)
                or not math.isfinite(float(raw_q))
            ):
                handler._send_json(
                    HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'quality' must be a finite number"}
                )
                return True
            q_val = round(float(raw_q))
        _send_admin_mutation(
            handler,
            lambda: {"preview_quality": state.set_preview_quality(mode=mode_val, quality=q_val)},
        )
    elif key == ("privacy",):
        body = handler._read_json_body()
        if body is None:
            handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return True
        mute_audio = body.get("mute_audio") if isinstance(body.get("mute_audio"), bool) else None
        dnd = body.get("dnd") if isinstance(body.get("dnd"), bool) else None
        _send_admin_mutation(
            handler,
            lambda: {"privacy_guard": state.set_privacy_guardrails(mute_audio=mute_audio, dnd=dnd)},
        )
    else:
        return False
    return True


def _try_moderator_admin_post(
    handler: RemoteRequestHandler, key: tuple[str, ...], client_ip: str
) -> bool:
    """Allow delegated Moderator actions without granting server/role/token admin access."""
    state = handler.server.state
    cookie_hdr = handler.headers.get("Cookie", "")
    ctl_hdr = handler.headers.get("X-Slider-Ctl", "")
    is_admin = state.is_admin_request(client_ip, cookie_hdr, ctl_hdr)
    if is_admin:
        return False
    # Moderators are strictly scoped to Q&A moderation only (no paint-wipe or client mute/ban/kick).
    if (
        len(key) == 2
        and key[0] == "qa"
        and key[1] in ("update", "merge", "clear", "anonymous")
        and state.is_moderator_or_admin_request(client_ip, cookie_hdr, ctl_hdr)
    ):
        _post_qa_admin(handler, key[1], is_admin=False, client_ip=client_ip)
        return True
    return False


def _post_security_pin(handler: RemoteRequestHandler) -> None:
    state = handler.server.state
    body = _parse_json_fields(
        handler,
        {"enabled": bool},
        optional={"pin": str},
        error_hint='Expected JSON {"enabled": bool, "pin"?: str}',
    )
    if body is None:
        return
    enabled = bool(body["enabled"])
    raw_pin = body.get("pin")
    caller_ip = handler.client_address[0]

    def _apply_pin() -> dict[str, Any]:
        pin_res = state.set_join_pin(
            enabled=enabled,
            pin=str(raw_pin) if raw_pin is not None else None,
            caller_ip=caller_ip,
        )
        adm_cookie = str(pin_res.pop("admin_pin_cookie", "") or "")
        if adm_cookie:
            handler._pending_pin_cookie = adm_cookie
        return {"pin": pin_res}

    _send_admin_mutation(handler, _apply_pin)


def _post_security_or_invites_admin(handler: RemoteRequestHandler, key: tuple[str, ...]) -> bool:
    state = handler.server.state
    if key == ("security", "pin"):
        _post_security_pin(handler)
        return True

    if key == ("security", "rotate-token"):
        body = handler._read_json_body() or {}
        raw_grace = body.get("grace_seconds", 60)
        if isinstance(raw_grace, bool) or not isinstance(raw_grace, int | float):
            handler._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'grace_seconds' must be numeric"}
            )
            return True
        grace_s = float(raw_grace)
        kick_guests = body.get("kick_guests") is True
        caller_ip = handler.client_address[0]
        _send_admin_mutation(
            handler,
            lambda: state.rotate_session_token(
                grace_seconds=grace_s, kick_guests=kick_guests, caller_ip=caller_ip
            ),
        )
        return True

    if key == ("invites",):
        body = handler._read_json_body() or {}
        ttl = body.get("ttl_seconds", 120)
        max_uses = body.get("max_uses", 1)
        role = str(body.get("role") or "presenter")
        view = str(body.get("view") or "presenter")
        label = str(body.get("label") or "")
        bypass_pin = bool(body.get("bypass_pin", True))
        try:
            inv = state.create_short_lived_invite(
                ttl_seconds=ttl,
                max_uses=max_uses,
                role=role,
                view=view,
                label=label,
                bypass_pin=bypass_pin,
            )
        except ValueError as exc:
            handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return True
        scheme = "https" if handler.server.is_tls else "http"
        host_hdr = (handler.headers.get("Host") or "").strip() or (
            f"127.0.0.1:{handler.server.server_address[1]}"
        )
        if state.invite_url:
            origin = state.invite_url.split(f"/{state.config.token}", 1)[0].rstrip("/")
        else:
            origin = f"{scheme}://{host_hdr}"
        invite_url = f"{origin}/invite/{inv.token}"
        qr_svg = ""
        try:
            qr_svg = format_qr_svg(encode_qr_matrix(invite_url))
        except ValueError:
            qr_svg = ""
        handler._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "invite": inv.to_public_dict(now_mono=state.join_security._clock(), include_token=False),
                "url": invite_url,
                "qr_svg": qr_svg,
                "tls_sha256": state.tls_sha256,
                "is_tls": bool(handler.server.is_tls),
                "state": state.get_admin_snapshot(),
            },
        )
        return True

    if key == ("invites", "revoke"):
        body = handler._read_json_body() or {}
        revoke_all = bool(body.get("all", False))
        invite_id = str(body.get("id") or "")
        try:
            revoked = state.revoke_short_lived_invite(invite_id, revoke_all=revoke_all)
        except KeyError as exc:
            handler._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": str(exc)})
            return True
        handler._send_json(
            HTTPStatus.OK, {"ok": True, "revoked": revoked, "state": state.get_admin_snapshot()}
        )
        return True

    if key == ("retention",):
        ret_body = handler._read_json_body()
        if ret_body is None:
            handler._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "Expected JSON retention policy object"},
            )
            return True
        raw_exit = ret_body.get("purge_on_exit")
        purge_exit: bool | None = None
        if raw_exit is not None:
            if not isinstance(raw_exit, bool):
                handler._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "'purge_on_exit' must be boolean"},
                )
                return True
            purge_exit = raw_exit
        _send_admin_mutation(
            handler,
            lambda: {"retention": state.update_retention_policy(purge_on_exit=purge_exit)},
        )
        return True

    if key == ("retention", "purge"):
        _send_admin_mutation(
            handler,
            lambda: {"purge_result": state.retention.purge_now(reason="admin_manual")},
        )
        return True

    return False


def handle_admin_post(handler: RemoteRequestHandler, tail: list[str], client_ip: str) -> None:
    """Handle ``/api/admin/*`` POST endpoints."""
    key = tuple(tail)
    public_handler = _PUBLIC_ADMIN_POST.get(key)
    if public_handler is not None:
        public_handler(handler, client_ip)
        return

    if _try_moderator_admin_post(handler, key, client_ip):
        return

    if not handler._require_admin():
        return

    if _post_simple_admin_route(handler, key, client_ip):
        return
    if _post_security_or_invites_admin(handler, key):
        return
    state = handler.server.state
    if key == ("annotations", "clear-client"):
        _post_annotations_clear_client(handler, client_ip, is_admin=True)
    elif key == ("annotations", "delete-stroke"):
        body = _parse_json_fields(
            handler,
            {"stroke_id": str},
            optional={"slide_key": str},
            error_hint='Expected JSON {"stroke_id": str, "slide_key"?: str}',
        )
        if body is not None:
            sid = str(body["stroke_id"])
            skey = str(body["slide_key"]) if body.get("slide_key") else None
            _send_admin_mutation(
                handler,
                lambda: {"deleted": state.delete_annotation_stroke(sid, slide_key=skey)},
            )
    elif key == ("trust",):
        _post_trust(handler, client_ip)
    elif key == ("transfer", "request"):
        _post_bool_or_str_setting(
            handler,
            field="ip",
            field_type=str,
            error_hint='Expected JSON {"ip": str}',
            apply_fn=lambda v: state.request_admin_transfer(str(v), from_ip=client_ip),
            result_key="pending_transfer",
        )
    elif key == ("transfer", "cancel"):
        state.cancel_admin_transfer()
        handler._send_json(HTTPStatus.OK, {"ok": True, "state": state.get_admin_snapshot()})
    elif key == ("transfer",):
        _post_transfer_direct(handler, client_ip)
    elif len(key) == 2 and key[0] == "clients":
        _post_clients_admin(handler, key[1], is_admin=True)
    elif len(key) == 2 and key[0] == "qa":
        _post_qa_admin(handler, key[1], is_admin=True, client_ip=client_ip)
    elif key == ("rehearsal",):
        _post_rehearsal_admin(handler)
    else:
        handler._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown admin endpoint"})
