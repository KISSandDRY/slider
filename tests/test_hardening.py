"""Targeted tests for security hardening, reliability, concurrency, and cross-platform fixes."""

from __future__ import annotations

import http.client
import io
import json
import logging
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import unittest
from unittest.mock import MagicMock, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from slider._priv import run_privileged_command
from slider._security import (
    const_eq,
    format_host_for_url,
    mask_token_in_text,
    sanitize_terminal_text,
)
from slider.backends.base import BackendError
from slider.backends.linux_ydotool import YdotoolBackend
from slider.backends.macos import MacOSBackend, resolve_macos_events
from slider.backends.mock import MockBackend
from slider.client_info import ClientResolver
from slider.config import ConfigError, RemoteConfig
from slider.ctl import (
    ControlError,
    LoopbackControlClient,
    build_daemon_child_argv,
    split_daemon_secret_flags,
)
from slider.deck_parsers import DeckError, load_deck
from slider.events import EventBus
from slider.firewall import detect_firewall_advice
from slider.hotspot import HotspotSession
from slider.log_buffer import LogBufferHandler
from slider.network import is_local_host_ip
from slider.presentation import PresentationState
from slider.preview import PreviewCache, PreviewFrame
from slider.server import create_server
from slider.session_file import LocalSessionInfo
from slider.state import ServerState
from slider.tray import _SystemAppIndicatorTray
from slider.tui_console import _ConsoleIO
from slider.window_info import WindowInfo, infer_icon_key
from slider.ws import OP_CONT, OP_PING, OP_TEXT, WebSocketError, read_ws_frame


class SecurityHelperTests(unittest.TestCase):
    def test_const_eq_handles_unicode_without_type_error(self) -> None:
        self.assertTrue(const_eq("pässwörd-🔑", "pässwörd-🔑"))
        self.assertFalse(const_eq("pässwörd-🔑", "password"))

    def test_sanitize_terminal_text_strips_csi_osc_and_controls(self) -> None:
        payload = "ok\x1b]52;c;ZWFzdGVy\x07\x1b[31mred\x1b[0m\x9b2J\r\nnext"
        cleaned = sanitize_terminal_text(payload)
        self.assertNotIn("\x1b", cleaned)
        self.assertNotIn("\x9b", cleaned)
        self.assertNotIn("\r", cleaned)
        self.assertNotIn("\n", cleaned)
        self.assertIn("ok", cleaned)
        self.assertIn("red", cleaned)
        self.assertIn("next", cleaned)

    def test_mask_token_and_ipv6_url_formatting(self) -> None:
        self.assertEqual(
            mask_token_in_text("https://192.168.0.5:41458/secretTok123/admin", "secretTok123"),
            "https://192.168.0.5:41458/<token>/admin",
        )
        self.assertEqual(format_host_for_url("fe80::1"), "[fe80::1]")
        self.assertEqual(format_host_for_url("[::1]"), "[::1]")
        self.assertEqual(format_host_for_url("192.168.1.5"), "192.168.1.5")

    def test_token_validation_blocks_cookie_and_url_delimiters(self) -> None:
        for bad in ("tok; Path=/", "tok/admin", "tok?x=1", "tok\nfoo", "päss", ""):
            with self.assertRaises(ConfigError):
                RemoteConfig(token=bad)
        cfg = RemoteConfig(token="AbC_123.-~")
        self.assertEqual(cfg.token, "AbC_123.-~")

    def test_is_local_host_ip_uses_interface_enumeration_not_bind_oracle(self) -> None:
        self.assertTrue(is_local_host_ip("127.0.0.1"))
        self.assertTrue(is_local_host_ip("::1"))
        # Public documentation IP must never be treated as local even if ip_nonlocal_bind=1.
        self.assertFalse(is_local_host_ip("203.0.113.99"))


class TransportAndDeckHardeningTests(unittest.TestCase):
    def test_ws_rejects_oversized_control_frame_and_excessive_fragments(self) -> None:
        # Masked PING with 126-byte payload violates RFC 6455 (max 125 for control frames).
        mask = b"\x01\x02\x03\x04"
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(b"A" * 126))
        frame = bytes([0x80 | OP_PING, 0x80 | 126]) + struct.pack("!H", 126) + mask + payload
        with self.assertRaises(WebSocketError):
            read_ws_frame(io.BytesIO(frame))

        # 33 text continuation fragments exceeds MAX_WS_FRAGMENTS=32.
        chunks = bytearray()
        chunks.extend(bytes([OP_TEXT, 0x80 | 1]) + mask + bytes([ord("a") ^ mask[0]]))
        for _ in range(32):
            chunks.extend(bytes([OP_CONT, 0x80 | 1]) + mask + bytes([ord("b") ^ mask[0]]))
        chunks.extend(bytes([0x80 | OP_CONT, 0x80 | 1]) + mask + bytes([ord("c") ^ mask[0]]))
        with self.assertRaises(WebSocketError):
            read_ws_frame(io.BytesIO(bytes(chunks)))

    def test_deck_parser_rejects_xxe_doctype_and_zip_bomb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # XXE / DOCTYPE in pptx slide XML
            xxe_pptx = Path(tmp) / "xxe.pptx"
            with zipfile.ZipFile(xxe_pptx, "w") as zf:
                zf.writestr(
                    "ppt/slides/slide1.xml",
                    '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "boom">]><p:sld/>',
                )
            with self.assertRaises(DeckError):
                load_deck(xxe_pptx, render_thumbnails=False)

            # High-compression-ratio zip bomb (>150x ratio on >64KB entry)
            bomb_pptx = Path(tmp) / "bomb.pptx"
            with zipfile.ZipFile(bomb_pptx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("ppt/slides/slide1.xml", "<a/>" + (" " * (300 * 1024)))
            with self.assertRaises(DeckError):
                load_deck(bomb_pptx, render_thumbnails=False)

    def test_subscription_close_sentinel_not_dropped_when_queue_full(self) -> None:
        bus = EventBus()
        sub = bus.subscribe()
        # Fill bounded queue completely
        for i in range(40):
            bus.publish("state", {"i": i})
        bus.close()
        # Drain until sentinel None is received
        saw_none = False
        for _ in range(40):
            item = sub.get(timeout=0.1)
            if item is None:
                saw_none = True
                break
        self.assertTrue(saw_none)

    def test_log_buffer_redacts_token_sanitizes_ansi_and_streams_export(self) -> None:
        buf = LogBufferHandler(maxlen=10, spool_max_bytes=4096)
        buf.set_redacted_token("SuperSecretToken99")
        try:
            for i in range(40):
                rec = logging.LogRecord(
                    "slider.test",
                    logging.INFO,
                    "test.py",
                    1,
                    f"line-{i} /SuperSecretToken99/admin \x1b[31mred\x1b[0m",
                    (),
                    None,
                )
                buf.emit(rec)
            entries = list(buf.iter_entries(min_level="INFO"))
            self.assertGreaterEqual(len(entries), 10)
            for item in entries:
                self.assertNotIn("SuperSecretToken99", item["message"])
                self.assertIn("/<token>/admin", item["message"])
                self.assertNotIn("\x1b", item["message"])
        finally:
            buf.close()
            page = buf.snapshot_page()
            self.assertEqual(page["spooled_count"], 0)
            self.assertEqual(page["spool_bytes"], 0)


class StateAndServerHardeningTests(unittest.TestCase):
    def test_unmute_clears_individual_mute_even_under_global_mute(self) -> None:
        state = ServerState(
            RemoteConfig(port=0, token="mute-tok", lock_ip=False),
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
        )
        try:
            state.authorize("mute-tok", "198.51.100.1")  # first admin
            state.authorize("mute-tok", "198.51.100.2")
            state.set_client_muted("198.51.100.2", True)
            self.assertTrue(state.is_client_muted("198.51.100.2"))

            state.set_all_clients_muted(True)
            state.set_client_muted("198.51.100.2", False)
            self.assertFalse(state.is_client_muted("198.51.100.2"))
            snap = state.get_admin_snapshot()
            c2 = next(c for c in snap["clients"] if c["ip"] == "198.51.100.2")
            self.assertFalse(c2["muted"])
        finally:
            state.close()

    def test_sync_from_window_preserves_parsed_slide_on_unmatched_window(self) -> None:
        pres = PresentationState(total_slides=10, current_slide=2, auto_discover=False)
        pres._unmatched_win_key = ("old.pdf", "evince")
        win = WindowInfo(
            title="other.pdf - Page 7 of 20",
            app_id="evince",
            icon_key="pdf",
            parsed_slide=7,
            parsed_total=20,
        )
        pres.sync_from_window(win)
        self.assertEqual(pres.current_slide, 7)

    def test_server_http_sec_fetch_site_and_ban_drops_sse_and_trigger_returns_blacked(self) -> None:
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="sec-tok",
            mode="presentation",
            lock_ip=False,
        )
        srv = create_server(cfg, MockBackend())
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        t.start()
        try:
            port = srv.server_address[1]
            # Cross-site Sec-Fetch-Site rejected on POST
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            conn.request(
                "POST",
                "/sec-tok/api/trigger/next",
                headers={"Sec-Fetch-Site": "cross-site"},
            )
            resp = conn.getresponse()
            resp.read()
            conn.close()
            self.assertEqual(resp.status, 403)

            # /api/trigger/blank returns authoritative is_blacked boolean
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            conn.request("POST", "/sec-tok/api/trigger/blank")
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(resp.status, 200)
            self.assertIn("is_blacked", data)

            # Transfer-Encoding rejected on JSON body read
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            conn.putrequest("POST", "/sec-tok/api/mouse/click")
            conn.putheader("Transfer-Encoding", "chunked")
            conn.putheader("Content-Type", "application/json")
            conn.endheaders(b'12\r\n{"button":"left"}\r\n0\r\n\r\n')
            resp = conn.getresponse()
            resp.read()
            conn.close()
            self.assertEqual(resp.status, 400)

            # Banning an IP closes its active SSE stream
            srv.state.authorize("sec-tok", "198.51.100.1")
            srv.state.authorize("sec-tok", "198.51.100.55")
            sub = srv.state.event_bus.subscribe()
            s1, s2 = socket.socketpair()
            try:
                srv.state.register_sse(sub, "198.51.100.55", sock=s1)
                srv.state.set_client_banned("198.51.100.55", True)
                saw_none = False
                for _ in range(10):
                    if sub.get(timeout=0.5) is None:
                        saw_none = True
                        break
                self.assertTrue(saw_none)
            finally:
                s1.close()
                s2.close()
                sub.close()
        finally:
            srv.shutdown()
            srv.server_close()
            srv.state.close()
            t.join(timeout=2)

    def test_preview_cache_get_preview_with_etag_returns_exact_matched_etag(self) -> None:
        cache = PreviewCache(enabled=True)
        cache._latest = PreviewFrame(
            data=b"\xff\xd8\xff\xd9",
            content_type="image/jpeg",
            captured_at=time.monotonic(),
            version=7,
        )
        cache._version = 9
        cache._dirty = False
        frame, not_mod, matched_etag = cache.get_preview_with_etag(
            WindowInfo(title="Slide", app_id="impress"),
            if_none_match='"7"',
        )
        self.assertIsNone(frame)
        self.assertTrue(not_mod)
        # Must return the matched frame ETag ("7"), not the drifted cache._version ("9")
        self.assertEqual(matched_etag, '"7"')


class CrossPlatformAndCtlHardeningTests(unittest.TestCase):
    def test_macos_hid_media_jxa_and_surrogate_pair_chunking(self) -> None:
        steps, scripts = resolve_macos_events(["media_play_pause"])
        self.assertEqual(steps, [])
        self.assertEqual(len(scripts), 1)
        self.assertIn('ObjC.import("AppKit")', scripts[0])
        self.assertIn("var k=16;", scripts[0])

        chunks_seen: list[int] = []

        class _FakeCG:
            def CGEventCreateKeyboardEvent(self, _src: object, _kc: int, _down: bool) -> int:
                return 1

            def CGEventKeyboardSetUnicodeString(self, _ev: int, length: int, _arr: object) -> None:
                chunks_seen.append(length)

            def CGEventPost(self, _tap: int, _ev: int) -> None:
                pass

            def CFRelease(self, _ev: int) -> None:
                pass

        backend = MacOSBackend(cg=_FakeCG(), check_accessibility=False)
        # 19 ASCII chars + 1 emoji (2 UTF-16 units) = 21 units; must split 19 + 2, never 20 + 1!
        backend.type_text("a" * 19 + "🚀")
        # Each chunk emits keydown + keyup
        self.assertEqual(chunks_seen, [19, 19, 2, 2])

    def test_ydotool_unicode_wtype_failure_falls_back_to_clipboard(self) -> None:
        backend = YdotoolBackend(auto_start_daemon=False)
        with (
            patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-0"}),
            patch("shutil.which", return_value="/usr/bin/wtype"),
            patch(
                "slider.backends.linux_ydotool.run_input_command",
                side_effect=BackendError("virtual keyboard unsupported"),
            ),
            patch("slider.backends.linux_ydotool.try_linux_clipboard_type", return_value=True) as clip,
        ):
            backend.type_text("привет")
        clip.assert_called_once()

    def test_priv_fails_fast_when_elevation_binary_missing(self) -> None:
        with self.assertRaises(FileNotFoundError):
            run_privileged_command(
                ["ufw", "allow", "41458/tcp"], "pkexec", which=lambda _: None, run=MagicMock()
            )
        with self.assertRaises(FileNotFoundError):
            run_privileged_command(
                ["ufw", "allow", "41458/tcp"], "sudo", which=lambda _: None, run=MagicMock()
            )

    def test_ctl_requires_tls_pin_and_splits_daemon_secrets_safely(self) -> None:
        sess = LocalSessionInfo(
            pid=1,
            host="127.0.0.1",
            port=41458,
            connect_host="127.0.0.1",
            is_tls=True,
            tls_sha256="",
            token="tok",
            ctl_secret="sec",
            invite_url="https://127.0.0.1:41458/tok/",
            mode="presentation",
            admin_mode="first",
            started_at=0.0,
        )
        client = LoopbackControlClient(sess)
        with self.assertRaises(ControlError):
            client._open_connection()

        # Option-value-aware stripping keeps "--title -d" intact
        argv = build_daemon_child_argv(
            ["-d", "--title", "-d", "--mode", "remote"], frozen=True, executable="/bin/slider"
        )
        self.assertEqual(
            argv, ["/bin/slider", "--title", "-d", "--mode", "remote", "--plain", "--_daemon-child"]
        )

        # Secret flags move into SLIDER_* env vars
        safe_args, env_map = split_daemon_secret_flags(
            [
                "--mode",
                "remote",
                "--admin-password",
                "s3cr3t",
                "--token=myTok",
                "--hotspot-password",
                "wifi1234",
            ]
        )
        self.assertEqual(safe_args, ["--mode", "remote"])
        self.assertEqual(
            env_map,
            {
                "SLIDER_ADMIN_PASSWORD": "s3cr3t",
                "SLIDER_TOKEN": "myTok",
                "SLIDER_HOTSPOT_PASSWORD": "wifi1234",
            },
        )

    def test_appindicator_tray_startup_failure_cleans_up_without_attribute_error(self) -> None:
        fake_img = MagicMock()
        fake_proc = MagicMock()
        fake_proc.stdout = io.StringIO("")
        fake_proc.stderr = io.StringIO("gi missing")
        fake_proc.stdin = MagicMock()
        fake_proc.poll.return_value = 1
        with (
            patch("subprocess.Popen", return_value=fake_proc),
            self.assertRaises(RuntimeError) as ctx,
        ):
            _SystemAppIndicatorTray(
                python_bin="/usr/bin/python3",
                icon_img=fake_img,
                title="Slider",
                has_qr=False,
                init_status="0 active",
                on_action=lambda _: None,
            )
        self.assertIn("gi missing", str(ctx.exception))

    def test_console_io_buffers_split_posix_escape_and_utf8_sequences(self) -> None:
        keys1, rem1 = _ConsoleIO.parse_posix_keys_buffered(b"\x1b[")
        self.assertEqual(keys1, [])
        self.assertEqual(rem1, b"\x1b[")
        keys2, rem2 = _ConsoleIO.parse_posix_keys_buffered(rem1 + b"A")
        self.assertEqual(keys2, ["UP"])
        self.assertEqual(rem2, b"")

        # Split 3-byte UTF-8 char (€ = \xe2\x82\xac)
        k1, r1 = _ConsoleIO.parse_posix_keys_buffered(b"\xe2\x82")
        self.assertEqual(k1, [])
        k2, r2 = _ConsoleIO.parse_posix_keys_buffered(r1 + b"\xac")
        self.assertEqual(k2, ["€"])
        self.assertEqual(r2, b"")

    def test_windows_hotspot_preserves_preexisting_tethering_on_stop(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> Any:
            calls.append(cmd)
            return MagicMock(
                returncode=0,
                stdout="SSID=UserNet\nPASS=pass1234\nIP=192.168.137.1\nWAS_ON=1\n",
                stderr="",
            )

        hs = HotspotSession(
            platform="win32",
            which=lambda n: "powershell.exe" if "powershell" in n else None,
            run=fake_run,
        )
        res = hs.start()
        self.assertTrue(res.started)
        self.assertTrue(hs.stop())
        # Should NOT invoke stop PowerShell because WAS_ON=1
        self.assertEqual(len(calls), 1)

    def test_window_icon_and_ufw_matching_tightened(self) -> None:
        self.assertEqual(infer_icon_key("Alacritty", "vim presentation.md"), "terminal")
        self.assertEqual(
            infer_icon_key("firefox", "Q4 Roadmap - Google Slides - Mozilla Firefox"), "slides"
        )

        def fake_run(cmd: list[str], **_kwargs: object) -> Any:
            if "systemctl" in cmd[0]:
                return MagicMock(returncode=0, stdout="active\n", stderr="")
            # ALLOW OUT must NOT suppress inbound firewall advice
            return MagicMock(
                returncode=0,
                stdout="Status: active\n\n41458/tcp ALLOW OUT Anywhere\n",
                stderr="",
            )

        advice = detect_firewall_advice(
            "0.0.0.0",
            41458,
            platform="linux",
            which=lambda n: f"/usr/bin/{n}" if n in ("systemctl", "ufw") else None,
            run=fake_run,
            is_root=True,
        )
        self.assertIsNotNone(advice)
        assert advice is not None
        self.assertEqual(advice.manager, "ufw")

    def test_frontend_admin_logs_module_and_clients_reconciliation_in_node(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not installed")
        js = r"""
import assert from "node:assert/strict";
import { appendLogsIncremental, prependLogsWithAnchor } from "./src/slider/web/admin_logs.js";

function makeEl(tag = "div") {
  const el = {
    tagName: tag.toUpperCase(),
    className: "",
    dataset: {},
    textContent: "",
    children: [],
    scrollTop: 0,
    clientHeight: 100,
    get scrollHeight() { return this.children.length * 20; },
    get firstElementChild() { return this.children[0] || null; },
    get lastElementChild() { return this.children[this.children.length - 1] || null; },
    appendChild(child) {
      if (child.isFragment) {
        for (const c of child.children) this.appendChild(c);
        return child;
      }
      child.parentNode = this;
      this.children.push(child);
      return child;
    },
    prepend(child) {
      const items = child.isFragment ? child.children : [child];
      for (const c of items) c.parentNode = this;
      this.children.unshift(...items);
    },
    replaceChildren(...nodes) {
      this.children = [];
      for (const n of nodes) this.appendChild(n);
    },
    remove() {
      if (this.parentNode) {
        const i = this.parentNode.children.indexOf(this);
        if (i >= 0) this.parentNode.children.splice(i, 1);
      }
    },
    querySelector(sel) {
      if (sel === ".log-line") return this.children.find((c) => c.className === "log-line") || null;
      return null;
    },
  };
  return el;
}

globalThis.document = {
  createElement: makeEl,
  createDocumentFragment() {
    const f = makeEl("frag");
    f.isFragment = true;
    return f;
  },
};

const feed = makeEl("div");
const trimmed1 = appendLogsIncremental({
  feedEl: feed,
  newEntries: [
    { seq: 10, ts: "10:00:00", level: "INFO", logger: "srv", message: "a" },
    { seq: 11, ts: "10:00:01", level: "INFO", logger: "srv", message: "b" },
  ],
  maxDomNodes: 3,
});
assert.equal(trimmed1, 0);
assert.equal(feed.children.length, 2);

const trimmedBottom = prependLogsWithAnchor({
  feedEl: feed,
  olderEntries: [
    { seq: 8, ts: "09:59:58", level: "INFO", logger: "srv", message: "old1" },
    { seq: 9, ts: "09:59:59", level: "INFO", logger: "srv", message: "old2" },
  ],
  maxDomNodes: 3,
});
assert.equal(trimmedBottom, 1);
assert.equal(feed.children.length, 3);
assert.equal(feed.children[0].dataset.seq, "8");
"""
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", js],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_token_redacting_filter_masks_msg_and_args(self) -> None:
        from slider._security import TokenRedactingFilter

        flt = TokenRedactingFilter("SecTok42")
        rec1 = logging.LogRecord(
            "slider.test", logging.INFO, "t.py", 1, "GET /SecTok42/admin from %s", ("/SecTok42/x",), None
        )
        self.assertTrue(flt.filter(rec1))
        self.assertEqual(rec1.getMessage(), "GET /<token>/admin from /<token>/x")

        rec2 = logging.LogRecord(
            "slider.test",
            logging.INFO,
            "t.py",
            1,
            "URL %(url)s",
            ({"url": "https://host/SecTok42/api"},),
            None,
        )
        self.assertTrue(flt.filter(rec2))
        self.assertEqual(rec2.getMessage(), "URL https://host/<token>/api")

    def test_presence_and_server_enforce_per_ip_caps(self) -> None:
        from slider.events import EventBus
        from slider.presence import MAX_SSE_PER_IP, MAX_WS_PER_IP, PresenceHub
        from slider.server import MAX_CONCURRENT_PER_IP

        hub = PresenceHub(on_notify=lambda: None, on_client_offline=lambda _ip: None)
        bus = EventBus()
        fake_socks: list[MagicMock] = []
        for _ in range(MAX_WS_PER_IP):
            sock = MagicMock()
            fake_socks.append(sock)
            self.assertTrue(hub.can_accept_ws("198.51.100.5"))
            hub.register_ws(sock, "198.51.100.5")
        self.assertFalse(hub.can_accept_ws("198.51.100.5"))
        self.assertTrue(hub.can_accept_ws("198.51.100.6"))

        for _ in range(MAX_SSE_PER_IP):
            sub = bus.subscribe()
            self.assertTrue(hub.can_accept_sse("198.51.100.5"))
            hub.register_sse(sub, "198.51.100.5")
        self.assertFalse(hub.can_accept_sse("198.51.100.5"))
        self.assertTrue(hub.can_accept_sse("198.51.100.6"))
        hub.close()
        bus.close()

        cfg = RemoteConfig(
            host="127.0.0.1", port=0, token="cap-tok", lock_ip=False, enable_preview=False
        )
        srv = create_server(cfg, MockBackend())
        try:
            srv._ip_conn_counts["203.0.113.9"] = MAX_CONCURRENT_PER_IP
            dummy_req = MagicMock()
            with patch.object(srv, "shutdown_request") as shut_mock:
                srv.process_request(dummy_req, ("203.0.113.9", 55555))
            shut_mock.assert_called_once_with(dummy_req)
            srv._ip_conn_counts.clear()
        finally:
            srv.server_close()
            srv.state.close()

    def test_untrust_client_revokes_unmuted_exemption_and_applies_muted_policy(self) -> None:
        from slider.trust_store import TrustStore

        with tempfile.TemporaryDirectory() as tmp:
            store = TrustStore(Path(tmp) / "trust.json")
            resolver = ClientResolver(enable_dns=False)
            state = ServerState(
                RemoteConfig(port=0, token="ut-tok", lock_ip=False, join_policy="muted"),
                MockBackend(),
                client_resolver=resolver,
                trust_store=store,
            )
            try:
                state.authorize("ut-tok", "198.51.100.1")  # first admin
                with patch.object(resolver, "resolve_mac_quick", return_value="aa:bb:cc:dd:ee:09"):
                    state.authorize("ut-tok", "198.51.100.9")
                    # Seed client MAC in resolver snapshot
                    with resolver._lock:
                        resolver._clients["198.51.100.9"].mac = "aa:bb:cc:dd:ee:09"
                    self.assertTrue(state.is_client_muted("198.51.100.9"))
                    state.trust_client(mac="aa:bb:cc:dd:ee:09", ip="198.51.100.9", trusted=True)
                    self.assertFalse(state.is_client_muted("198.51.100.9"))

                    # Untrusting must revoke _unmuted_ips and restore muted join policy
                    state.trust_client(mac="AA-BB-CC-DD-EE-09", ip="198.51.100.9", trusted=False)
                    self.assertTrue(state.is_client_muted("198.51.100.9"))
            finally:
                state.close()

    def test_admin_cookie_supports_slider_admin_and_legacy_ps_admin(self) -> None:
        from slider.admin_policy import AdminAuthPolicy

        self.assertEqual(AdminAuthPolicy.extract_admin_cookie("slider_admin=newtok"), "newtok")
        self.assertEqual(AdminAuthPolicy.extract_admin_cookie("ps_admin=oldtok"), "oldtok")
        self.assertEqual(
            AdminAuthPolicy.extract_admin_cookie("ps_admin=oldtok; slider_admin=newtok"), "newtok"
        )

    def test_set_mode_replaces_mode_snapshot_atomically(self) -> None:
        state = ServerState(
            RemoteConfig(port=0, token="snap-tok", mode="presentation", lock_ip=False),
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
        )
        try:
            snap_before = state._mode_snapshot
            self.assertEqual(snap_before.mode, "presentation")
            self.assertTrue(snap_before.presentation_hud)
            state.set_mode("media")
            snap_after = state._mode_snapshot
            self.assertIsNot(snap_before, snap_after)
            self.assertEqual(snap_after.mode, "media")
            self.assertFalse(snap_after.presentation_hud)
            self.assertIsNotNone(state.get_action("play_pause"))
            self.assertIsNone(state.get_action("blank"))
        finally:
            state.close()

    def test_admin_clients_reconciler_removes_initial_loading_text_node(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed")
        js = r"""
import assert from "node:assert/strict";
import { renderFilteredClients } from "./src/slider/web/admin_clients.js";

function makeText(text) {
  const node = {
    nodeType: 3,
    textContent: text,
    parent: null,
    remove() {
      if (!this.parent) return;
      const i = this.parent.childNodes.indexOf(this);
      if (i >= 0) this.parent.childNodes.splice(i, 1);
      this.parent = null;
    },
  };
  return node;
}

function makeEl(tag) {
  const el = {
    nodeType: 1,
    tagName: tag.toUpperCase(),
    className: "",
    dataset: {},
    textContent: "",
    title: "",
    disabled: false,
    parent: null,
    childNodes: [],
    get children() {
      return this.childNodes.filter((n) => n.nodeType === 1);
    },
    get classList() {
      return {
        contains: (c) => el.className.split(/\s+/).includes(c),
      };
    },
    addEventListener() {},
    querySelector(sel) {
      if (sel === ".device-meta") {
        return this.children.find((c) => c.className.includes("device-meta")) || null;
      }
      return null;
    },
    appendChild(child) {
      child.remove?.();
      child.parent = el;
      el.childNodes.push(child);
      return child;
    },
    insertBefore(child, ref) {
      child.remove?.();
      child.parent = el;
      const idx = ref ? el.childNodes.indexOf(ref) : -1;
      if (idx >= 0) el.childNodes.splice(idx, 0, child);
      else el.childNodes.push(child);
      return child;
    },
    remove() {
      if (!el.parent) return;
      const i = el.parent.childNodes.indexOf(el);
      if (i >= 0) el.parent.childNodes.splice(i, 1);
      el.parent = null;
    },
    replaceChildren(...nodes) {
      el.childNodes.forEach((c) => { c.parent = null; });
      el.childNodes = [];
      nodes.forEach((n) => el.appendChild(n));
    },
  };
  return el;
}

globalThis.document = { createElement: makeEl };

const listEl = makeEl("div");
listEl.appendChild(makeText("Loading..."));
assert.equal(listEl.childNodes.length, 1);

renderFilteredClients({
  listEl,
  searchEl: { value: "" },
  clients: [
    { ip: "192.168.1.20", role: "admin", online: true, ws: true, requests: 3, last_seen_ago_s: 0 },
  ],
  activeFilters: new Set(),
  pendingTransferState: null,
  adminMode: "first",
  trustStoreEnabled: true,
  postAdmin: () => {},
});

assert.equal(listEl.childNodes.length, 1);
assert.equal(listEl.childNodes[0].nodeType, 1);
assert.equal(listEl.childNodes[0].dataset.clientIp, "192.168.1.20");
"""
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", js],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_ip_lock_and_first_admin_roam_across_ip_change_via_cookie_and_mac(self) -> None:
        resolver = ClientResolver(enable_dns=False)
        state = ServerState(
            RemoteConfig(
                port=0, token="roam-tok", lock_ip=True, admin_mode="first", join_policy="reject"
            ),
            MockBackend(),
            client_resolver=resolver,
        )
        try:
            # 1. Phone joins from IP A -> claims IP lock, first-join Admin, and receives bound cookie
            self.assertTrue(state.authorize("roam-tok", "198.51.100.10", user_agent="Android/Chrome"))
            self.assertEqual(state.authorized_ip, "198.51.100.10")
            self.assertEqual(state.get_admin_ip(), "198.51.100.10")
            cookie_a = state.get_client_cookie_for_ip("198.51.100.10")
            self.assertTrue(len(cookie_a) >= 20)

            # 2. Unauthorized other phone from IP B without cookie is rejected
            self.assertFalse(state.authorize("roam-tok", "198.51.100.99", user_agent="iPhone/Safari"))
            self.assertEqual(state.authorized_ip, "198.51.100.10")

            # 3. Same phone roams Wi-Fi to IP C (even with randomized/missing MAC) presenting its cookie
            self.assertTrue(
                state.authorize(
                    "roam-tok",
                    "198.51.100.25",
                    user_agent="Android/Chrome",
                    cookie_header=f"slider_client={cookie_a}",
                )
            )
            self.assertEqual(state.authorized_ip, "198.51.100.25")
            self.assertEqual(state.get_admin_ip(), "198.51.100.25")
            self.assertTrue(state.is_admin_request("198.51.100.25"))
            self.assertFalse(state.is_admin_request("198.51.100.10"))
            self.assertEqual(state.get_client_cookie_for_ip("198.51.100.25"), cookie_a)

            # 4. MAC-only fallback is rejected while previous authorized IP is still online,
            #    and once offline it migrates IP lock ONLY (never hijacking admin_ip or cookie).
            with patch.object(resolver, "resolve_mac_quick", return_value="aa:bb:cc:dd:ee:42"):
                self.assertTrue(
                    state.authorize(
                        "roam-tok",
                        "198.51.100.25",
                        cookie_header=f"slider_client={cookie_a}",
                    )
                )
                # Still online -> MAC-only spoof cannot steal lock
                self.assertFalse(state.authorize("roam-tok", "198.51.100.30"))
                self.assertEqual(state.authorized_ip, "198.51.100.25")

                # Simulate old IP going offline -> MAC fallback migrates IP lock, not admin role
                state._http_last_seen.clear()
                self.assertTrue(state.authorize("roam-tok", "198.51.100.30"))
            self.assertEqual(state.authorized_ip, "198.51.100.30")
            self.assertEqual(state.get_admin_ip(), "198.51.100.25")
            self.assertNotEqual(state.get_client_cookie_for_ip("198.51.100.30"), cookie_a)

            # 5. Releasing IP lock clears bound cookie so a new phone can claim lock cleanly
            state.release_ip_lock()
            self.assertIsNone(state.authorized_ip)
            self.assertIsNone(state._authorized_client_cookie)
        finally:
            state.close()

    def test_banned_client_cannot_bypass_ban_by_roaming_ip_with_cookie(self) -> None:
        resolver = ClientResolver(enable_dns=False)
        state = ServerState(
            RemoteConfig(port=0, token="ban-roam-tok", lock_ip=False, admin_mode="first"),
            MockBackend(),
            client_resolver=resolver,
        )
        try:
            self.assertTrue(state.authorize("ban-roam-tok", "198.51.100.1"))  # admin
            self.assertTrue(state.authorize("ban-roam-tok", "198.51.100.2"))  # regular client
            cookie_c2 = state.get_client_cookie_for_ip("198.51.100.2")
            self.assertTrue(cookie_c2)

            state.set_client_banned("198.51.100.2", True)
            # Roaming to a brand new IP while presenting the banned client's cookie must fail
            self.assertFalse(
                state.authorize(
                    "ban-roam-tok",
                    "198.51.100.77",
                    cookie_header=f"slider_client={cookie_c2}",
                )
            )
        finally:
            state.close()

    def test_server_sets_slider_client_cookie_for_remote_clients(self) -> None:
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="ck-tok",
            mode="presentation",
            lock_ip=True,
            enable_preview=False,
        )
        srv = create_server(cfg, MockBackend())
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        t.start()
        try:
            port = srv.server_address[1]
            # Treat loopback as a remote LAN IP to verify Set-Cookie emission on HTTP response
            with patch("slider.state.is_local_host_ip", return_value=False):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                conn.request("GET", "/ck-tok/api/health")
                resp = conn.getresponse()
                resp.read()
                set_cookie = resp.getheader("Set-Cookie") or ""
                conn.close()
            self.assertEqual(resp.status, 200)
            self.assertIn("slider_client=", set_cookie)
            self.assertIn("HttpOnly", set_cookie)
            self.assertIn("Path=/ck-tok", set_cookie)
        finally:
            srv.shutdown()
            srv.server_close()
            srv.state.close()
            t.join(timeout=2.0)

    def test_presence_ws_preview_queue_isolates_slow_client_and_bounds_backlog(self) -> None:
        from slider.presence import PresenceHub
        from slider.preview import PreviewFrame

        hub = PresenceHub(on_notify=lambda: None, on_client_offline=lambda _ip: None)
        slow_started = threading.Event()
        slow_release = threading.Event()
        slow_versions: list[int] = []
        fast_versions: list[int] = []
        fast_done = threading.Event()

        def slow_send(_op: int, payload: bytes) -> None:
            ver = int.from_bytes(payload[5:9], "big")
            slow_versions.append(ver)
            if len(slow_versions) == 1:
                slow_started.set()
                slow_release.wait(timeout=3.0)

        def fast_send(_op: int, payload: bytes) -> None:
            ver = int.from_bytes(payload[5:9], "big")
            fast_versions.append(ver)
            if ver == 5:
                fast_done.set()

        sock_slow = MagicMock()
        sock_fast = MagicMock()
        hub.register_ws(sock_slow, "198.51.100.1", send_frame=slow_send)
        hub.register_ws(sock_fast, "198.51.100.2", send_frame=fast_send)
        try:
            for ver in range(1, 6):
                frame = PreviewFrame(
                    data=b"img",
                    content_type="image/jpeg",
                    version=ver,
                    captured_at=float(ver),
                )
                queued = hub.broadcast_ws_preview(frame)
                self.assertEqual(queued, 2)
                if ver == 1:
                    self.assertTrue(slow_started.wait(timeout=2.0))
            # Fast client receives frame 5 immediately while slow client is still blocked on frame 1!
            self.assertTrue(fast_done.wait(timeout=2.0))
            self.assertIn(5, fast_versions)
            self.assertEqual(slow_versions, [1])
            slow_release.set()
        finally:
            slow_release.set()
            hub.close()

    def test_appindicator_uses_isolated_module_file_not_inline_dash_c(self) -> None:
        from slider.tray_appindicator import _resolve_bridge_script_path, _SystemAppIndicatorTray

        bridge_path = _resolve_bridge_script_path()
        self.assertIsNotNone(bridge_path)
        assert bridge_path is not None
        self.assertTrue(bridge_path.name == "tray_appindicator.py")

        actions: list[str] = []
        action_evt = threading.Event()
        captured_cmd: list[str] = []

        class _FakeStdout:
            def __init__(self) -> None:
                self._lines = iter(["ready\n", "show\n", "ignored_bad_cmd\n"])

            def readline(self) -> str:
                return next(self._lines, "")

            def __iter__(self) -> object:
                return self

            def __next__(self) -> str:
                return next(self._lines)

            def close(self) -> None:
                pass

        fake_proc = MagicMock()
        fake_proc.stdout = _FakeStdout()
        fake_proc.stderr = io.StringIO("")
        fake_proc.stdin = MagicMock()
        fake_proc.poll.return_value = None

        def _fake_popen(cmd: list[str], **_kw: object) -> MagicMock:
            captured_cmd.extend(cmd)
            return fake_proc

        def _on_action(cmd: str) -> None:
            actions.append(cmd)
            action_evt.set()

        fake_img = MagicMock()
        with patch("slider.tray_appindicator.subprocess.Popen", side_effect=_fake_popen):
            tray = _SystemAppIndicatorTray(
                python_bin="/usr/bin/python3",
                icon_img=fake_img,
                title="Slider",
                has_qr=True,
                init_status="0 active",
                on_action=_on_action,
            )
            try:
                self.assertEqual(captured_cmd[0:3], ["/usr/bin/python3", "-I", str(bridge_path)])
                self.assertNotIn("-c", captured_cmd)
                self.assertTrue(action_evt.wait(timeout=2.0))
                self.assertEqual(actions, ["show"])
                tray.set_status("1 active\ninjected")
                fake_proc.stdin.write.assert_any_call("status:1 active injected\n")
            finally:
                tray.stop()


if __name__ == "__main__":
    unittest.main()
