"""Strict HMAC-SHA256 signed loopback Local REST & Webhook management API (/api/v1/local/*)."""

from __future__ import annotations

from http import HTTPStatus
import json
from typing import Any
from urllib.parse import urlsplit

from .network import is_loopback_host
from .webhooks import WEBHOOK_EVENTS, verify_http_signature

MAX_LOCAL_API_BODY_BYTES = 16_384


def _read_raw_body(handler: Any, *, max_bytes: int = MAX_LOCAL_API_BODY_BYTES) -> bytes | None:
    if handler.headers.get("Transfer-Encoding"):
        handler.close_connection = True
        return None
    raw_len = handler.headers.get("Content-Length", "0")
    try:
        length = int(raw_len)
    except ValueError:
        handler.close_connection = True
        return None
    if length == 0:
        return b""
    if length < 0 or length > max_bytes:
        handler.close_connection = True
        return None
    return bytes(handler.rfile.read(length))


def _authenticate_local_request(
    handler: Any, *, method: str, send_body: bool = True
) -> tuple[bytes, dict[str, Any] | None] | None:
    """Enforce loopback-only + strict HMAC-SHA256 authentication on ``/api/v1/local/*``."""
    client_ip = handler.client_address[0]
    if not is_loopback_host(client_ip):
        handler._send_json(
            HTTPStatus.FORBIDDEN,
            {
                "ok": False,
                "error_code": "loopback_only",
                "error": "Local automation API is restricted to loopback (127.0.0.1 / ::1).",
            },
            send_body=send_body,
        )
        return None

    raw_body = _read_raw_body(handler) if method == "POST" else b""
    if raw_body is None:
        handler._send_json(
            HTTPStatus.BAD_REQUEST,
            {"ok": False, "error": "Invalid or oversized request body."},
            send_body=send_body,
        )
        return None

    raw_path = urlsplit(handler.path).path
    timestamp = handler.headers.get("X-Slider-Timestamp", "")
    signature = handler.headers.get("X-Slider-Signature", "")
    secret = handler.server.state.local_api_secret
    ok, reason = verify_http_signature(secret, timestamp, method, raw_path, raw_body, signature)
    if not ok:
        handler._send_json(
            HTTPStatus.UNAUTHORIZED,
            {"ok": False, "error_code": "invalid_signature", "error": reason},
            send_body=send_body,
        )
        return None

    if method != "POST":
        return raw_body, None
    if not raw_body:
        return raw_body, {}
    try:
        parsed = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        handler._send_json(
            HTTPStatus.BAD_REQUEST,
            {"ok": False, "error": "Request body must be valid JSON."},
            send_body=send_body,
        )
        return None
    if not isinstance(parsed, dict):
        handler._send_json(
            HTTPStatus.BAD_REQUEST,
            {"ok": False, "error": "JSON body must be an object."},
            send_body=send_body,
        )
        return None
    return raw_body, parsed


def _build_local_status(state: Any) -> dict[str, Any]:
    pres = state.presentation
    clients_all = state.client_resolver.snapshot_all()
    online_ips = state.presence.online_ips() if hasattr(state.presence, "online_ips") else set()
    online_cnt = sum(
        1 for c in clients_all if isinstance(c, dict) and str(c.get("ip") or "") in online_ips
    )
    qa_snap = state.qa.snapshot(include_pending=True, is_admin=True)
    qa_items = qa_snap.get("questions") or []
    qa_pending = sum(1 for q in qa_items if isinstance(q, dict) and q.get("status") == "pending")
    reh = state.rehearsal.snapshot()
    return {
        "ok": True,
        "mode": state.config.mode,
        "slide": int(pres.current_slide) if pres is not None else 1,
        "total_slides": int(pres.total_slides) if (pres and pres.total_slides) else None,
        "deck_name": (pres.deck.deck_title if (pres and pres.deck) else ""),
        "is_blacked": bool(pres.is_blacked) if pres is not None else False,
        "clients_online": online_cnt,
        "clients_total": len(clients_all),
        "qa_enabled": bool(qa_snap.get("enabled")),
        "qa_pending": qa_pending,
        "rehearsal": {
            "enabled": bool(reh.get("enabled")),
            "running": bool(reh.get("running")),
            "paused": bool(reh.get("paused")),
            "elapsed_s": float(reh.get("elapsed_s") or 0.0),
            "overtime": bool(reh.get("overtime")),
        },
        "uptime_s": round(state.uptime_seconds(), 2),
        "webhooks": state.webhooks.stats(),
    }


def _execute_local_action(state: Any, body: dict[str, Any]) -> tuple[HTTPStatus, dict[str, Any]]:
    action_id = str(body.get("action") or "").strip().lower()
    if not action_id:
        return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Missing 'action' field."}

    if action_id == "jump":
        raw_slide = body.get("slide")
        if isinstance(raw_slide, bool) or not isinstance(raw_slide, int) or raw_slide < 1:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'slide' must be a positive integer."}
        new_slide = state.jump_to_slide(raw_slide, client_ip="127.0.0.1", user_agent="Slider-LocalAPI")
        return HTTPStatus.OK, {"ok": True, "action": "jump", "slide": new_slide}

    if action_id == "mode":
        target_mode = str(body.get("mode") or "").strip()
        if not target_mode:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Missing 'mode' field."}
        try:
            canonical = state.set_mode(target_mode)
        except ValueError as exc:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)}
        return HTTPStatus.OK, {"ok": True, "action": "mode", "mode": canonical}

    if action_id == "black_screen":
        pres = state.presentation
        want = body.get("enabled")
        act = state.get_action("blank")
        if act is None:
            return HTTPStatus.BAD_REQUEST, {
                "ok": False,
                "error": "Black screen unavailable in this mode.",
            }
        if want is None or (pres is not None and bool(pres.is_blacked) != bool(want)):
            state.trigger_action(act, client_ip="127.0.0.1", user_agent="Slider-LocalAPI")
        return HTTPStatus.OK, {
            "ok": True,
            "action": "black_screen",
            "is_blacked": bool(pres.is_blacked) if pres is not None else False,
        }

    if action_id == "rehearsal":
        cmd = str(body.get("command") or "start").strip().lower()
        raw_target = body.get("target_minutes")
        has_target = raw_target is not None
        target_f = (
            float(raw_target)
            if isinstance(raw_target, int | float) and not isinstance(raw_target, bool)
            else None
        )
        try:
            res = state.control_rehearsal(cmd, target_minutes=target_f, has_target=has_target)
        except ValueError as exc:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)}
        return HTTPStatus.OK, {"ok": True, "action": "rehearsal", "rehearsal": res}

    if action_id == "clear_ink":
        removed = state.panic_clear_overlay()
        return HTTPStatus.OK, {"ok": True, "action": "clear_ink", "removed": int(removed)}

    if action_id == "mute_all":
        muted = bool(body.get("muted", True))
        state.set_all_clients_muted(muted)
        return HTTPStatus.OK, {"ok": True, "action": "mute_all", "muted": muted}

    configured = state.get_action(action_id)
    if configured is None:
        return HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Unknown local action: {action_id!r}"}
    elapsed_ms = state.trigger_action(configured, client_ip="127.0.0.1", user_agent="Slider-LocalAPI")
    return HTTPStatus.OK, {"ok": True, "action": configured.id, "elapsed_ms": round(elapsed_ms, 2)}


def handle_local_api_get(handler: Any, tail: list[str], *, send_body: bool = True) -> None:
    """Handle ``GET /<token>/api/v1/local/*`` with strict loopback HMAC verification."""
    if _authenticate_local_request(handler, method="GET", send_body=send_body) is None:
        return
    state = handler.server.state
    if tail == ["status"]:
        handler._send_json(HTTPStatus.OK, _build_local_status(state), send_body=send_body)
        return
    if tail == ["webhooks"]:
        handler._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "events": list(WEBHOOK_EVENTS),
                "webhooks": state.webhooks.list_subscriptions(),
                "stats": state.webhooks.stats(),
            },
            send_body=send_body,
        )
        return
    handler._send_json(
        HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown local API route."}, send_body=send_body
    )


def handle_local_api_post(handler: Any, tail: list[str]) -> None:
    """Handle ``POST /<token>/api/v1/local/*`` with strict loopback HMAC verification."""
    auth = _authenticate_local_request(handler, method="POST")
    if auth is None:
        return
    _raw_body, body = auth
    assert body is not None
    state = handler.server.state

    if tail == ["action"]:
        status, payload = _execute_local_action(state, body)
        handler._send_json(status, payload)
        return

    if tail == ["webhooks"]:
        if str(body.get("action") or "").strip().lower() == "test":
            sub_id = str(body.get("id") or "").strip() or None
            queued = state.webhooks.send_test_ping(sub_id=sub_id)
            handler._send_json(HTTPStatus.OK, {"ok": True, "queued": queued})
            return
        url = str(body.get("url") or "").strip()
        raw_events = body.get("events")
        events_seq = raw_events if isinstance(raw_events, list) else None
        label = str(body.get("label") or "").strip()
        try:
            sub = state.webhooks.add_subscription(url, events=events_seq, label=label)
        except ValueError as exc:
            handler._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        handler._send_json(HTTPStatus.CREATED, {"ok": True, "webhook": sub.to_public_dict()})
        return

    handler._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown local API route."})


def handle_local_api_delete(handler: Any, tail: list[str]) -> None:
    """Handle ``DELETE /<token>/api/v1/local/webhooks/<id>`` with strict loopback HMAC."""
    if _authenticate_local_request(handler, method="DELETE") is None:
        return
    state = handler.server.state
    if len(tail) == 2 and tail[0] == "webhooks" and tail[1]:
        removed = state.webhooks.remove_subscription(tail[1])
        if not removed:
            handler._send_json(
                HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Webhook {tail[1]!r} not found."}
            )
            return
        handler._send_json(HTTPStatus.OK, {"ok": True, "removed": tail[1]})
        return
    handler._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown local API route."})
