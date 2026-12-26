"""Tests for strict HMAC-SHA256 Local REST API (/api/v1/local/*) and outgoing webhooks."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading
import time
from typing import Any
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from slider.backends.mock import MockBackend
from slider.cli_args import build_parser
from slider.config import ConfigError, RemoteConfig, build_config
from slider.presentation import PresentationState
from slider.server import create_server
from slider.webhooks import (
    WEBHOOK_EVENTS,
    WebhookDispatcher,
    sign_http_request,
    sign_payload,
    validate_webhook_url,
    verify_http_signature,
    verify_webhook_signature,
)
from slider.window_info import WindowInfo


class _FakeSlideshowInspector:
    """Deterministic slideshow window inspector for slide/black-screen webhook tests."""

    def detect_source_name(self) -> str:
        return "fake"

    def get_active_window(self, *, force_refresh: bool = False) -> WindowInfo:
        return WindowInfo(
            title="Keynote.pptx - Slide Show",
            app_id="soffice.bin",
            is_fullscreen=True,
        )


class WebhookUnitTests(unittest.TestCase):
    """Pure unit tests for HMAC signing, replay checks, URL validation, and dispatcher."""

    def test_hmac_signing_replay_guard_and_tamper_detection(self) -> None:
        secret = "super-secret-hmac-key"
        now = 1_750_000_000.0
        ts = str(int(now))
        body = b'{"action":"next"}'
        path = "/tok123/api/v1/local/action"

        sig = sign_http_request(secret, ts, "POST", path, body)
        self.assertTrue(sig.startswith("sha256="))
        ok, err = verify_http_signature(secret, ts, "POST", path, body, sig, now=now)
        self.assertTrue(ok, err)

        # Tampered body, method, path, secret, or expired timestamp all fail
        self.assertFalse(
            verify_http_signature(secret, ts, "POST", path, b'{"action":"prev"}', sig, now=now)[0]
        )
        self.assertFalse(verify_http_signature(secret, ts, "GET", path, body, sig, now=now)[0])
        self.assertFalse(
            verify_http_signature(secret, ts, "POST", "/tok123/api/v1/local/status", body, sig, now=now)[
                0
            ]
        )
        self.assertFalse(verify_http_signature("wrong-secret", ts, "POST", path, body, sig, now=now)[0])
        ok_old, err_old = verify_http_signature(
            secret, str(int(now - 120)), "POST", path, body, sig, now=now
        )
        self.assertFalse(ok_old)
        self.assertIn("replay window", err_old)
        self.assertFalse(verify_http_signature(secret, ts, "POST", path, body, "badprefix", now=now)[0])

        # Outgoing webhook payload HMAC helper
        wh_sig = sign_payload(secret, ts, body)
        self.assertTrue(verify_webhook_signature(secret, ts, body, wh_sig, now=now))
        self.assertFalse(verify_webhook_signature(secret, ts, b"{}", wh_sig, now=now))
        self.assertFalse(verify_webhook_signature(secret, str(int(now - 120)), body, wh_sig, now=now))

    def test_url_and_config_validation_and_cli_flags(self) -> None:
        self.assertEqual(
            validate_webhook_url("http://127.0.0.1:8123/api/webhook/slider"),
            "http://127.0.0.1:8123/api/webhook/slider",
        )
        for bad in ("", "ftp://127.0.0.1/hook", "javascript:alert(1)", "http://127.0.0.1/\nbad"):
            with self.assertRaises(ValueError):
                validate_webhook_url(bad)
        with self.assertRaises(ConfigError):
            RemoteConfig(webhooks=("ftp://bad.local/hook",))

        parser = build_parser()
        args = parser.parse_args(
            [
                "--webhook",
                "http://127.0.0.1:9001/hook",
                "--webhook",
                "http://127.0.0.1:9002/obs",
                "--webhook-secret",
                "my-hmac-key",
            ]
        )
        cfg = build_config(webhooks=args.webhook, webhook_secret=args.webhook_secret)
        self.assertEqual(len(cfg.webhooks), 2)
        self.assertEqual(cfg.webhook_secret, "my-hmac-key")

    def test_dispatcher_retries_and_stats(self) -> None:
        attempts = 0
        delivered_ev = threading.Event()

        def _flaky_sender(url: str, headers: dict[str, str], body: bytes, timeout: float) -> int:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise TimeoutError("transient timeout")
            delivered_ev.set()
            return 200

        disp = WebhookDispatcher(secret="sec123", sender=_flaky_sender)
        try:
            disp.add_subscription("http://127.0.0.1:9999/hook", events=["on_slide_change"])
            queued = disp.emit("on_slide_change", {"slide": 2})
            self.assertEqual(queued, 1)
            self.assertTrue(delivered_ev.wait(timeout=2.0))
            # Wait briefly for counter increment
            time.sleep(0.05)
            st = disp.stats()
            self.assertEqual(st["delivered"], 1)
            self.assertEqual(st["failed"], 0)
            self.assertEqual(attempts, 2)
        finally:
            disp.close()


class LocalApiAndWebhookIntegrationTests(unittest.TestCase):
    """End-to-end HTTP tests for strict HMAC loopback REST API and signed webhook deliveries."""

    def setUp(self) -> None:
        self.secret = "integration-hmac-secret-99"
        self.token = "local-api-tok-12345"
        self.received: list[dict[str, Any]] = []
        self.received_ev = threading.Event()
        parent = self

        class _Receiver(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(n)
                parent.received.append(
                    {
                        "event": self.headers.get("X-Slider-Event", ""),
                        "timestamp": self.headers.get("X-Slider-Timestamp", ""),
                        "signature": self.headers.get("X-Slider-Signature", ""),
                        "delivery": self.headers.get("X-Slider-Delivery", ""),
                        "raw": raw,
                        "json": json.loads(raw.decode("utf-8")),
                    }
                )
                parent.received_ev.set()
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.hook_srv = HTTPServer(("127.0.0.1", 0), _Receiver)
        self.hook_url = f"http://127.0.0.1:{self.hook_srv.server_address[1]}/hook"
        self.hook_thread = threading.Thread(target=self.hook_srv.serve_forever, daemon=True)
        self.hook_thread.start()

        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token=self.token,
            lock_ip=False,
            qa_enabled=True,
            qa_moderation=True,
            ephemeral=True,
            enable_overlay=False,
            enable_preview=False,
            webhook_secret=self.secret,
        )
        pres = PresentationState(total_slides=10, current_slide=1, use_disk_cache=False)
        self.srv = create_server(
            cfg,
            MockBackend(),
            presentation=pres,
            window_inspector=_FakeSlideshowInspector(),  # type: ignore[arg-type]
        )
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv_thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.srv_thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.srv_thread.join(timeout=2.0)
        self.hook_srv.shutdown()
        self.hook_srv.server_close()
        self.hook_thread.join(timeout=2.0)

    def _signed_request(
        self,
        method: str,
        subpath: str,
        payload: dict[str, Any] | None = None,
        *,
        secret: str | None = None,
        timestamp: str | None = None,
        extra_headers: dict[str, str] | None = None,
        omit_sig: bool = False,
    ) -> tuple[int, dict[str, Any]]:
        path = f"/{self.token}{subpath}"
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8") if payload is not None else b""
        ts = timestamp if timestamp is not None else str(int(time.time()))
        headers: dict[str, str] = {}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if not omit_sig:
            headers["X-Slider-Timestamp"] = ts
            headers["X-Slider-Signature"] = sign_http_request(
                secret if secret is not None else self.secret, ts, method, path, body
            )
        if extra_headers:
            headers.update(extra_headers)
        req = Request(
            self.base + path, data=(body if method == "POST" else None), headers=headers, method=method
        )
        try:
            with urlopen(req, timeout=3.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            with err:
                return err.code, json.loads(err.read().decode("utf-8"))

    def test_strict_hmac_rejects_unsigned_and_ctl_header_only(self) -> None:
        # Even with valid X-Slider-Ctl header, strict HMAC-only rejects unsigned requests with 401
        code, data = self._signed_request(
            "GET",
            "/api/v1/local/status",
            omit_sig=True,
            extra_headers={"X-Slider-Ctl": self.srv.state.ctl_secret},
        )
        self.assertEqual(code, 401)
        self.assertEqual(data.get("error_code"), "invalid_signature")

        # Expired timestamp rejected with 401
        code_exp, _ = self._signed_request(
            "GET",
            "/api/v1/local/status",
            timestamp=str(int(time.time()) - 180),
        )
        self.assertEqual(code_exp, 401)

        # Wrong secret rejected with 401
        code_bad, _ = self._signed_request(
            "POST",
            "/api/v1/local/action",
            {"action": "next"},
            secret="wrong-secret",
        )
        self.assertEqual(code_bad, 401)

    def test_non_loopback_rejected_with_403(self) -> None:
        from unittest.mock import MagicMock

        from slider.local_api import handle_local_api_get

        handler = MagicMock()
        handler.client_address = ("192.168.1.55", 50000)
        handler.headers = {}
        handler.path = f"/{self.token}/api/v1/local/status"
        handler.server = self.srv
        handle_local_api_get(handler, ["status"])
        handler._send_json.assert_called_once()
        status_arg, payload_arg = handler._send_json.call_args.args[:2]
        self.assertEqual(int(status_arg), 403)
        self.assertEqual(payload_arg["error_code"], "loopback_only")

    def test_status_actions_webhooks_crud_and_signed_deliveries(self) -> None:
        # 1. GET /api/v1/local/status
        code, status = self._signed_request("GET", "/api/v1/local/status")
        self.assertEqual(code, 200)
        self.assertTrue(status["ok"])
        self.assertEqual(status["mode"], "presentation")
        self.assertEqual(status["slide"], 1)

        # 2. Register outgoing webhook via POST /api/v1/local/webhooks
        code, reg = self._signed_request(
            "POST",
            "/api/v1/local/webhooks",
            {
                "url": self.hook_url,
                "events": list(WEBHOOK_EVENTS),
                "label": "OBS-Local",
            },
        )
        self.assertEqual(code, 201)
        sub_id = reg["webhook"]["id"]
        self.assertEqual(reg["webhook"]["label"], "OBS-Local")

        # 3. GET /api/v1/local/webhooks lists it
        code, listed = self._signed_request("GET", "/api/v1/local/webhooks")
        self.assertEqual(code, 200)
        self.assertEqual(len(listed["webhooks"]), 1)

        # 4. Trigger slide change, black screen, Q&A approval, mode switch & client join/leave
        code, act_next = self._signed_request("POST", "/api/v1/local/action", {"action": "next"})
        self.assertEqual(code, 200)
        self.assertEqual(act_next["action"], "next")

        code, act_jump = self._signed_request(
            "POST", "/api/v1/local/action", {"action": "jump", "slide": 5}
        )
        self.assertEqual(code, 200)
        self.assertEqual(act_jump["slide"], 5)

        code, act_blk = self._signed_request(
            "POST", "/api/v1/local/action", {"action": "black_screen", "enabled": True}
        )
        self.assertEqual(code, 200)
        self.assertTrue(act_blk["is_blacked"])

        # Q&A pending -> approve emits on_qa_approved
        q = self.srv.state.submit_qa_question(
            "Will OBS switch scenes?", client_id="198.51.100.7", author="Alex"
        )
        self.srv.state.moderate_qa_question(q["id"], action="approve", is_admin=True)

        # Mode switch emits on_mode_change
        code, act_mode = self._signed_request(
            "POST", "/api/v1/local/action", {"action": "mode", "mode": "remote"}
        )
        self.assertEqual(code, 200)
        self.assertEqual(act_mode["mode"], "remote")

        # Wait for deliveries to arrive at our real local receiver
        deadline = time.monotonic() + 3.0
        expected = {"on_slide_change", "on_black_screen", "on_qa_approved", "on_mode_change"}
        while time.monotonic() < deadline:
            seen = {r["event"] for r in self.received}
            if expected.issubset(seen):
                break
            time.sleep(0.05)

        seen_events = {r["event"] for r in self.received}
        self.assertTrue(expected.issubset(seen_events), f"Missing events: {expected - seen_events}")

        # Verify every single delivered webhook carried a valid HMAC-SHA256 signature!
        for rec in self.received:
            self.assertTrue(
                verify_webhook_signature(self.secret, rec["timestamp"], rec["raw"], rec["signature"]),
                f"Invalid HMAC signature on {rec['event']}",
            )
            self.assertTrue(rec["delivery"])
            self.assertEqual(rec["json"]["event"], rec["event"])

        # 5. DELETE /api/v1/local/webhooks/<id> removes subscription
        code, rem = self._signed_request("DELETE", f"/api/v1/local/webhooks/{sub_id}")
        self.assertEqual(code, 200)
        self.assertEqual(rem["removed"], sub_id)

        code_404, _ = self._signed_request("DELETE", f"/api/v1/local/webhooks/{sub_id}")
        self.assertEqual(code_404, 404)


if __name__ == "__main__":
    unittest.main()
