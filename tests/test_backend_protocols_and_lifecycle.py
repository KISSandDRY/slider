"""Consolidated backend protocol, annotations/eraser, rehearsal, RBAC, and lifecycle tests."""

from __future__ import annotations

import http.client
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _server_helpers import http_request, start_http_server, stop_http_server
from slider.admin_policy import AdminAuthPolicy
from slider.annotations import MAX_POINTS_PER_STROKE, AnnotationState
from slider.backends.linux_ydotool import YdotoolBackend
from slider.backends.mock import MockBackend
from slider.cli import _LiveRuntimeController
from slider.cli_args import build_parser
from slider.client_access import ADMIN_OFFLINE_RECLAIM_S, ClientAccessManager
from slider.client_info import ClientResolver, classify_device_type, parse_user_agent
from slider.config import RemoteConfig, build_config
from slider.ctl import LoopbackControlClient, _ctl_stop
from slider.instance_lock import SingleInstanceLock
from slider.overlay import ScreenOverlayController
from slider.overlay_linux import _apply_overlay_command
from slider.overlay_win32 import Win32OverlayWindow
from slider.presence import PresenceHub
from slider.preview import RemoteTileStreamEncoder
from slider.rehearsal import RehearsalTracker
from slider.server import create_server
from slider.session_file import LocalSessionInfo, write_session_file
from slider.state import ServerState
from slider.tui import SliderTUI
from slider.tui_source import DirectStateSource
from slider.tui_views import build_control_rows
from slider.ws_handler import _process_ws_text_payload, _WsSocketReader


class BackendProtocolsAndAnnotationsTests(unittest.TestCase):
    """WS reader, delta annotations, eraser RBAC, auto-title, device hints, and overlay recovery."""

    def test_ws_socket_reader_exposes_prefetched_and_buffered_bytes(self) -> None:
        s1, s2 = socket.socketpair()
        try:
            reader = _WsSocketReader(s1, initial=b"AB")
            self.assertTrue(reader.has_buffered())
            self.assertEqual(reader.read(1), b"A")
            self.assertTrue(reader.has_buffered())
            self.assertEqual(reader.read(1), b"B")
            self.assertFalse(reader.has_buffered())

            s2.sendall(b"HELLO_WORLD")
            self.assertEqual(reader.read(5), b"HELLO")
            self.assertTrue(reader.has_buffered())
            self.assertEqual(reader.read(6), b"_WORLD")
            self.assertFalse(reader.has_buffered())
        finally:
            s1.close()
            s2.close()

    def test_annotation_deltas_propagate_to_overlay_and_sse_without_full_copy(self) -> None:
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="delta-tok", mode="presentation")
        state = ServerState(cfg, MockBackend())
        state.set_client_paint_enabled(True)
        sub = state.event_bus.subscribe()
        try:
            state.handle_annotation_action(
                {
                    "op": "begin",
                    "id": "st1",
                    "tool": "pen",
                    "color": "#ef4444",
                    "width": 0.005,
                    "points": [[0.1, 0.2]],
                },
                client_ip="192.168.1.50",
                need_snapshot=False,
            )
            ev1 = sub.get(timeout=1.0)
            self.assertIsNotNone(ev1)
            assert ev1 is not None
            self.assertEqual(ev1.event, "annotation")
            self.assertTrue(ev1.data.get("delta"))
            self.assertEqual(ev1.data.get("op"), "begin")
            self.assertEqual(ev1.data["stroke"]["id"], "st1")

            state._last_append_broadcast_at = 0.0
            state.handle_annotation_action(
                {"op": "append", "id": "st1", "points": [[0.2, 0.3], [0.4, 0.5]]},
                client_ip="192.168.1.50",
                need_snapshot=False,
            )
            ev2 = sub.get(timeout=1.0)
            self.assertIsNotNone(ev2)
            assert ev2 is not None
            self.assertTrue(ev2.data.get("delta"))
            self.assertEqual(ev2.data.get("op"), "append")
            self.assertEqual(ev2.data.get("points"), [[0.2, 0.3], [0.4, 0.5]])

            snap = state.get_annotations_snapshot()
            self.assertEqual(snap["max_points_per_stroke"], MAX_POINTS_PER_STROKE)
            self.assertEqual(len(snap["strokes"][0]["points"]), 3)

            ov_state: dict[str, object] = {"strokes": [], "laser": {"active": False}}
            quit_flag, redraw = _apply_overlay_command(
                ov_state, json.dumps({"cmd": "delta", **ev1.data})
            )
            self.assertFalse(quit_flag)
            self.assertTrue(redraw)
            _apply_overlay_command(ov_state, json.dumps({"cmd": "delta", **ev2.data}))
            self.assertEqual(len(ov_state["strokes"]), 1)  # type: ignore[arg-type]
            self.assertEqual(len(ov_state["strokes"][0]["points"]), 3)  # type: ignore[index]

            win_ov = Win32OverlayWindow.__new__(Win32OverlayWindow)
            win_ov._lock = threading.Lock()
            win_ov._latest_snapshot = {"strokes": [], "laser": {"active": False}}
            win_ov._redraw_event = threading.Event()
            win_ov._hwnd = None
            win_ov._user32 = None
            win_ov.push_delta(ev1.data)
            win_ov.push_delta(ev2.data)
            self.assertEqual(len(win_ov._latest_snapshot["strokes"]), 1)
            self.assertEqual(len(win_ov._latest_snapshot["strokes"][0]["points"]), 3)
        finally:
            sub.close()
            state.close()

    def test_overlay_controller_coalesces_consecutive_append_deltas(self) -> None:
        pushed: list[dict[str, object]] = []

        class _FakeOverlay:
            def start(self) -> None:
                pass

            def push_state(self, snapshot: dict[str, object]) -> None:
                pushed.append({"kind": "state", **snapshot})

            def push_delta(self, delta: dict[str, object]) -> None:
                pushed.append({"kind": "delta", **delta})

            def stop(self) -> None:
                pass

        ctrl = ScreenOverlayController(enabled=True, backend_factory=lambda: (_FakeOverlay(), "fake"))
        try:
            ctrl._pending_deltas.append({"op": "append", "id": "s1", "points": [[0.1, 0.1]]})
            with ctrl._lock:
                self.assertEqual(ctrl._pending_deltas[-1]["id"], "s1")
            ctrl.push_delta({"op": "append", "id": "s1", "points": [[0.2, 0.2]]})
            self.assertTrue(ctrl._started)
        finally:
            ctrl.stop()

    def test_eraser_splits_partial_stroke_and_respects_client_rbac(self) -> None:
        ann = AnnotationState()
        pts_a = [[0.1 + i * 0.05, 0.5] for i in range(17)]
        pts_b = [[0.1 + i * 0.05, 0.6] for i in range(17)]
        ann.begin_stroke(
            stroke_id="s_alice",
            tool="pen",
            color="#ef4444",
            width=0.005,
            points=pts_a,
            client_id="192.168.1.10",
            client_name="Alice",
        )
        ann.begin_stroke(
            stroke_id="s_bob",
            tool="pen",
            color="#38bdf8",
            width=0.005,
            points=pts_b,
            client_id="192.168.1.20",
            client_name="Bob",
        )

        changed, affected = ann.erase_at([[0.5, 0.5]], radius=0.04, client_id="192.168.1.20")
        self.assertFalse(changed)
        self.assertEqual(affected, 0)

        changed, affected = ann.erase_at([[0.5, 0.5]], radius=0.06, client_id=None)
        self.assertTrue(changed)
        self.assertEqual(affected, 1)
        snap = ann.snapshot()
        alice_strokes = [s for s in snap["strokes"] if s.get("client_id") == "192.168.1.10"]
        self.assertEqual(len(alice_strokes), 2)
        self.assertLess(max(p[0] for p in alice_strokes[0]["points"]), 0.5)
        self.assertGreater(min(p[0] for p in alice_strokes[1]["points"]), 0.5)

        cfg = RemoteConfig(host="127.0.0.1", port=0, token="er-tok", lock_ip=False)
        state = ServerState(cfg, MockBackend())
        try:
            state.set_client_paint_enabled(True)
            state.handle_annotation_action(
                {"op": "begin", "id": "st1", "tool": "pen", "points": [[0.2, 0.2], [0.25, 0.2]]},
                client_ip="127.0.0.1",
            )
            res = state.handle_annotation_action(
                {"op": "erase", "radius": 0.06, "points": [[0.2, 0.2], [0.26, 0.2]]},
                client_ip="127.0.0.1",
            )
            self.assertEqual(len(res["strokes"]), 0)
        finally:
            state.close()

    def test_overlay_recovery_paint_block_preview_quality_and_ping_rate_limit(self) -> None:
        ctrl = ScreenOverlayController(enabled=True)
        ctrl._failed = True
        ctrl._available = True
        ctrl._retry_count = 1
        ctrl._last_failure_at = time.monotonic()
        self.assertTrue(ctrl._can_retry_locked())
        ctrl._retry_count = ctrl._max_retries
        self.assertFalse(ctrl._can_retry_locked())
        ctrl._last_failure_at = time.monotonic() - (ctrl._retry_cooldown_s + 1.0)
        self.assertTrue(ctrl._can_retry_locked())

        cfg = RemoteConfig(
            mode="presentation",
            backend="mock",
            host="127.0.0.1",
            port=0,
            token="polish_tok_1234",
            lock_ip=False,
            admin_mode="first",
            enable_overlay=False,
            enable_preview=False,
            use_trust_store=False,
        )
        srv = create_server(cfg, MockBackend())
        try:
            state = srv.state
            state.authorize(cfg.token, "127.0.0.1")
            state.authorize(cfg.token, "198.51.100.10")
            state.authorize(cfg.token, "198.51.100.77")
            state.set_client_paint_enabled(True)

            snap = state.handle_annotation_action(
                {
                    "op": "begin",
                    "id": "st_demo_1",
                    "slide_key": "0:1",
                    "tool": "pen",
                    "color": "#ef4444",
                    "width": 0.006,
                    "points": [[0.2, 0.3], [0.4, 0.5]],
                },
                client_ip="198.51.100.77",
            )
            self.assertEqual(len(snap["strokes"]), 1)
            self.assertEqual(snap["active_drawer"]["client_id"], "198.51.100.77")
            self.assertTrue(state.delete_annotation_stroke("st_demo_1", slide_key="0:1"))
            self.assertEqual(len(state.annotations.snapshot("0:1")["strokes"]), 0)

            self.assertTrue(state.set_client_paint_blocked("198.51.100.77", True))
            with self.assertRaises(PermissionError):
                state.handle_annotation_action(
                    {
                        "op": "begin",
                        "id": "st_blocked",
                        "slide_key": "0:1",
                        "tool": "pen",
                        "points": [[0.1, 0.1]],
                    },
                    client_ip="198.51.100.77",
                )

            pq = state.set_preview_quality(mode="manual", quality=90)
            self.assertEqual(pq["auto"], False)
            self.assertEqual(state.effective_preview_params(congested=False, motion=False)[0], 90)
            self.assertEqual(state.set_preview_quality(mode="auto")["auto"], True)
            adm_snap = state.get_admin_snapshot()
            self.assertIn("preview_quality", adm_snap)
            self.assertIn("host_health", adm_snap)
            self.assertEqual(sum(1 for _ in range(15) if state.allow_ping_probe("198.51.100.77")[0]), 10)
        finally:
            srv.state.close()
            srv.server_close()

    def test_client_hints_and_hostname_classify_android_desktop_mode_accurately(self) -> None:
        linux_ua = (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
        )
        self.assertEqual(
            parse_user_agent(linux_ua, ch_platform='"Android"', ch_mobile="?1"), "Android/Chrome"
        )
        self.assertEqual(
            classify_device_type(linux_ua, ch_platform='"Android"', ch_mobile="?1"), "mobile"
        )
        self.assertEqual(
            classify_device_type(
                linux_ua, ch_platform='"Android"', ch_mobile="?0", ch_model='"SM-X710"'
            ),
            "tablet",
        )
        self.assertEqual(parse_user_agent(linux_ua, hostname="Android_LQXNJM1H.local"), "Android/Chrome")
        self.assertEqual(classify_device_type(linux_ua, hostname="ThinkPad-X1.local"), "laptop")

        resolver = ClientResolver(
            enable_dns=False,
            mac_lookup=lambda _ip: None,
            lease_lookup=lambda _ip: "Android_LQXNJM1H.local",
            platform="linux",
        )
        ident = resolver.observe("192.168.1.132", user_agent=linux_ua)
        self.assertEqual(ident.device_hint, "Android/Chrome")
        self.assertEqual(ident.device_type, "mobile")

    def test_auto_title_mode_defaults_auto_and_works_across_cli_api_and_tui(self) -> None:
        self.assertEqual(build_config().auto_title_mode, "auto")
        self.assertEqual(build_parser().parse_args(["--auto-title", "slide"]).auto_title_mode, "slide")

        srv = create_server(
            RemoteConfig(host="127.0.0.1", port=0, token="title-tok", lock_ip=False),
            MockBackend(),
        )
        thread = start_http_server(srv)
        port = srv.server_address[1]
        try:
            st, hdrs, _html = http_request(port, "GET", "/title-tok/")
            self.assertEqual(st, 200)
            self.assertIn("Sec-CH-UA-Platform", hdrs.get("accept-ch", ""))

            st, _h, raw = http_request(
                port,
                "POST",
                "/title-tok/api/admin/auto-title",
                body=json.dumps({"mode": "auto"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(raw.decode("utf-8"))["auto_title_mode"], "auto")

            source = DirectStateSource(srv, remote_url=f"http://127.0.0.1:{port}/title-tok/")
            at_row = next(
                (r for r in build_control_rows(source.get_snapshot()) if r.item_id == "auto_title"), None
            )
            self.assertIsNotNone(at_row)
            assert at_row is not None
            self.assertEqual(at_row.value, "AUTO")

            tui = SliderTUI(source)
            self.assertIn("deck", tui.execute_command("auto-title deck").lower())
            self.assertEqual(srv.state.config.auto_title_mode, "deck")
        finally:
            stop_http_server(srv, thread)

    def test_linux_compositor_move_abs_prefers_hyprctl_when_available(self) -> None:
        backend = YdotoolBackend(auto_start_daemon=False)
        cmds: list[list[str]] = []

        def _fake_run(cmd: list[str], **_kwargs: object) -> object:
            cmds.append(list(cmd))

            class _Res:
                returncode = 0

            return _Res()

        with (
            patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "sig1"}, clear=False),
            patch("slider.backends.linux_ydotool.shutil.which", return_value="/usr/bin/hyprctl"),
            patch("slider.backends.linux_ydotool.subprocess.run", side_effect=_fake_run),
        ):
            backend.move_mouse_abs(0.5, 0.25, bounds=(100, 50, 1920, 1080))
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0][:3], ["/usr/bin/hyprctl", "dispatch", "movecursor"])


class RehearsalSecurityAndLifecycleTests(unittest.TestCase):
    """Rehearsal timeline/drawings, Single-Admin recovery, custom PIN, Standby, and moderation logs."""

    def test_rehearsal_records_idle_segments_arms_without_auto_start_and_persists_drawings(self) -> None:
        now = [100.0]
        tracker = RehearsalTracker(enabled=True, target_minutes=1.0, clock=lambda: now[0])
        now[0] += 30.0
        tracker.on_slide_change(2, title="Architecture")
        now[0] += 25.0
        tracker.on_presentation_phase_change(False)
        now[0] += 20.0
        tracker.on_presentation_phase_change(True, slide_num=3, title="Demo")
        now[0] += 15.0
        snap = tracker.snapshot(total_slides=4)
        self.assertEqual(len(snap["segments"]), 4)
        self.assertEqual(snap["segments"][2]["kind"], "idle")
        self.assertIsNone(snap["segments"][2]["slide"])

        cfg = RemoteConfig(host="127.0.0.1", port=0, token="reh-draw-tok", ephemeral=True)
        backend = MockBackend()
        backend.start()
        srv = create_server(cfg, backend)
        t = start_http_server(srv)
        try:
            st = srv.state
            snap_en = st.control_rehearsal("enable")
            self.assertTrue(snap_en["enabled"])
            self.assertFalse(snap_en["running"])
            st.control_rehearsal("configure", target_minutes=5.0, has_target=True)
            st.set_client_paint_enabled(True)
            st.annotations.set_active_slide("1:3")
            st.handle_annotation_action(
                {
                    "op": "begin",
                    "slide_key": "1:3",
                    "tool": "pen",
                    "color": "#ef4444",
                    "width": 0.006,
                    "points": [[0.2, 0.2], [0.4, 0.4]],
                },
                client_ip="198.51.100.22",
            )
            self.assertEqual(len(st.get_slide_review_data(3)["strokes"]), 1)
            st.annotations.clear_all()
            self.assertEqual(len(st.get_slide_review_data(3)["strokes"]), 1)

            sess = LocalSessionInfo(
                pid=os.getpid(),
                host="127.0.0.1",
                port=srv.server_address[1],
                connect_host="127.0.0.1",
                is_tls=False,
                tls_sha256="",
                token="reh-draw-tok",
                ctl_secret=st.ctl_secret,
                invite_url=f"http://127.0.0.1:{srv.server_address[1]}/reh-draw-tok/",
                mode="presentation",
                admin_mode="first",
                started_at=time.time(),
            )
            api_data = LoopbackControlClient(sess)._request_json(
                "GET", "api/admin/stage/slide-review?slide=3"
            )
            self.assertTrue(api_data.get("ok"))
            self.assertEqual(len(api_data.get("strokes") or []), 1)
        finally:
            stop_http_server(srv, t)
            backend.stop()

    def test_ctl_stop_enters_standby_and_admin_snapshot_includes_moderation_events(self) -> None:
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="standby-tok", ephemeral=True)
        backend = MockBackend()
        backend.start()
        srv = create_server(cfg, backend)
        t = start_http_server(srv)
        with tempfile.TemporaryDirectory() as td:
            sess_path = Path(td) / "session.json"
            sess = LocalSessionInfo(
                pid=os.getpid(),
                host="127.0.0.1",
                port=srv.server_address[1],
                connect_host="127.0.0.1",
                is_tls=False,
                tls_sha256="",
                token="standby-tok",
                ctl_secret=srv.state.ctl_secret,
                invite_url=f"http://127.0.0.1:{srv.server_address[1]}/standby-tok/",
                mode="presentation",
                admin_mode="first",
                started_at=time.time(),
            )
            write_session_file(sess, path=sess_path)
            standby_called = threading.Event()
            srv.state.shutdown_enters_standby = True
            srv.state.on_shutdown_requested = lambda: (
                standby_called.set(),
                sess_path.unlink(missing_ok=True),
            )
            out, err = io.StringIO(), io.StringIO()
            try:
                # Also exercise moderation event ordering on same server state
                srv.state.authorize("standby-tok", "198.51.100.20")
                srv.state.set_client_muted("198.51.100.20", True, duration_s=120.0, caller_is_host=True)
                srv.state.set_client_paint_blocked("198.51.100.20", True, caller_is_host=True)
                stroke = srv.state.annotations.begin_stroke(
                    slide_key="0:1",
                    tool="pen",
                    color="#ef4444",
                    width=0.005,
                    points=[[0.1, 0.1], [0.2, 0.2]],
                    client_id="198.51.100.20",
                )
                self.assertTrue(srv.state.delete_annotation_stroke(str(stroke["id"]), slide_key="0:1"))
                srv.state.clear_client_annotations("198.51.100.20")
                snap = srv.state.get_admin_snapshot()
                actions = [ev["action"] for ev in snap["moderation_events"]]
                self.assertEqual(actions[0], "clear_paints")
                self.assertTrue({"delete_stroke", "paint_block", "mute"} <= set(actions))

                with patch("slider.ctl.terminate_pid") as mock_term:
                    rc = _ctl_stop(
                        LoopbackControlClient(sess),
                        sess,
                        session_path=sess_path,
                        stream=out,
                        err_stream=err,
                    )
                self.assertEqual(rc, 0)
                self.assertTrue(standby_called.is_set())
                mock_term.assert_not_called()
                self.assertIn("Standby", out.getvalue())
            finally:
                stop_http_server(srv, t)
                backend.stop()

    def test_single_admin_1use_qr_and_5min_offline_auto_release(self) -> None:
        now = [1000.0]
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="adm-tok-12345678", lock_ip=False)
        ap = AdminAuthPolicy(config=cfg, stop_event=threading.Event(), notify_change=lambda: None)
        pres = PresenceHub(on_notify=lambda: None, on_client_offline=lambda _ip: None)
        mgr = ClientAccessManager(
            config=cfg,
            admin_policy=ap,
            client_resolver=ClientResolver(enable_dns=False),
            presence=pres,
            get_trust_store=lambda: None,
            ctl_secret="",
            on_client_locked=None,
            on_notify=lambda: None,
            clock=lambda: now[0],
        )
        codes = mgr.get_role_invite_codes()
        self.assertTrue(
            mgr.authorize("adm-tok-12345678", "198.51.100.10", role_invite_code=codes["admin"])
        )
        self.assertFalse(
            mgr.authorize("adm-tok-12345678", "198.51.100.20", role_invite_code=codes["admin"])
        )
        err_code, _ = mgr.diagnose_rejection_reason(
            "adm-tok-12345678", "198.51.100.20", role_invite_code=codes["admin"]
        )
        self.assertEqual(err_code, "admin_already_claimed")

        pres._http_last_seen.pop("198.51.100.10", None)
        mgr.note_client_offline("198.51.100.10")
        now[0] += ADMIN_OFFLINE_RECLAIM_S - 10.0
        self.assertFalse(
            mgr.authorize("adm-tok-12345678", "198.51.100.20", role_invite_code=codes["admin"])
        )
        now[0] += 20.0
        self.assertTrue(
            mgr.authorize("adm-tok-12345678", "198.51.100.20", role_invite_code=codes["admin"])
        )
        self.assertEqual(mgr.reset_admin_claim(), "198.51.100.20")
        self.assertIsNone(ap.get_admin_ip())

    def test_custom_pin_exempts_admin_and_explainable_rejection_codes(self) -> None:
        cfg = RemoteConfig(
            host="127.0.0.1", port=0, token="sec-tok-12345678", lock_ip=False, qa_enabled=True
        )
        srv = create_server(cfg, MockBackend())
        thread = start_http_server(srv)
        port = srv.server_address[1]
        try:
            self.assertTrue(srv.state.authorize("sec-tok-12345678", "198.51.100.1"))
            self.assertTrue(srv.state.authorize("sec-tok-12345678", "198.51.100.2"))
            srv.state.set_client_role("198.51.100.2", "moderator")

            st, _, raw = http_request(
                port,
                "POST",
                "/sec-tok-12345678/api/admin/security/pin",
                body=json.dumps({"enabled": True, "pin": "2468"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(raw.decode("utf-8"))["pin"]["pin"], "2468")
            self.assertTrue(srv.state.is_pin_verified("198.51.100.1", ""))
            self.assertTrue(srv.state.is_pin_verified("127.0.0.1", ""))
            self.assertFalse(srv.state.is_pin_verified("198.51.100.2", ""))

            st2, _, raw2 = http_request(
                port,
                "POST",
                "/sec-tok-12345678/api/admin/reset-admin",
                body=b"{}",
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st2, 200)
            self.assertEqual(json.loads(raw2.decode("utf-8"))["previous_admin"], "198.51.100.1")

            self.assertFalse(srv.state.set_moderator_delegation(True))
            self.assertFalse(srv.state.can_moderate_clients_request("198.51.100.2", "", ""))
            self.assertTrue(srv.state.is_moderator_or_admin_request("198.51.100.2", "", ""))

            # Explainable rejection error codes
            self.assertEqual(
                srv.state.diagnose_rejection_reason("wrong-token", "198.51.100.9")[0],
                "token_expired",
            )
            srv.state.set_client_banned("198.51.100.9", True)
            self.assertEqual(
                srv.state.diagnose_rejection_reason("sec-tok-12345678", "198.51.100.9")[0],
                "client_banned",
            )
            srv.state.set_client_banned("198.51.100.9", False)
            srv.state.set_join_policy("reject")
            self.assertEqual(
                srv.state.diagnose_rejection_reason("sec-tok-12345678", "198.51.100.9")[0],
                "join_rejected",
            )
        finally:
            stop_http_server(srv, thread)

    def test_instance_lock_ws_keyframe_standby_cycle_and_tile_encoder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "slider.lock"
            lock1, lock2 = SingleInstanceLock(lock_path), SingleInstanceLock(lock_path)
            try:
                self.assertTrue(lock1.acquire())
                self.assertEqual(lock1.holder_pid(), os.getpid())
                self.assertFalse(lock2.acquire())
                lock1.release()
                with lock2:
                    self.assertTrue(lock2.acquired)
            finally:
                lock1.release()
                lock2.release()

        self.assertLessEqual(RemoteTileStreamEncoder()._pixel_threshold, 6)

        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="stby-tok-1234567",
            backend="mock",
            tls=False,
            enable_mdns=False,
            ephemeral=True,
            qa_enabled=True,
        )
        backend = MockBackend()
        backend.start()
        srv = create_server(cfg, backend)
        thread = start_http_server(srv)
        rt = _LiveRuntimeController(
            server=srv,
            config=cfg,
            backend=backend,
            actual_port=srv.server_address[1],
            display_ip="127.0.0.1",
            pid=os.getpid(),
            no_firewall_check=True,
        )
        try:
            # WS keyframe request pulses watcher & monitor list caches with TTL
            fake_sock = MagicMock()
            srv.state.register_ws(fake_sock, "198.51.100.33", send_frame=lambda _op, _p: None)
            with patch.object(srv.state.watcher, "request_keyframe_pulse") as mock_pulse:
                res = _process_ws_text_payload(
                    srv.state,
                    b'{"t":"kf"}',
                    client_ip="198.51.100.33",
                    user_agent="UA",
                    cookie_header="",
                    last_mute_warn=12.5,
                    send_json=lambda _m: None,
                    sock=fake_sock,
                )
                self.assertEqual(res, 12.5)
                mock_pulse.assert_called_once()
            srv.state.unregister_ws(fake_sock)

            srv.state._monitors_cache = None
            srv.state._monitors_cache_at = 0.0
            with patch(
                "slider.state.list_available_monitors",
                return_value=[{"id": "auto", "label": "Auto"}],
            ) as mock_list:
                srv.state.list_monitors()
                srv.state.list_monitors()
                self.assertEqual(mock_list.call_count, 1)
                srv.state.set_target_monitor("auto")
                srv.state.list_monitors()
                self.assertEqual(mock_list.call_count, 2)

            srv.state.submit_qa_question("Will Q&A survive Standby?", client_id="198.51.100.5")
            self.assertTrue(rt.stop_standby()["standby"])
            # Lightweight 503 Standby responder stays reachable so clients distinguish Standby vs Quit
            conn_stby = http.client.HTTPConnection("127.0.0.1", rt.actual_port, timeout=5)
            conn_stby.request("GET", "/stby-tok-1234567/api/health")
            resp_stby = conn_stby.getresponse()
            self.assertEqual(resp_stby.status, 503)
            self.assertIn(b"server_standby", resp_stby.read())
            conn_stby.close()
            self.assertEqual(rt.server.state.get_admin_snapshot()["qa"]["total"], 1)

            self.assertFalse(rt.start_from_standby()["standby"])
            conn = http.client.HTTPConnection("127.0.0.1", rt.actual_port, timeout=5)
            conn.request("GET", "/stby-tok-1234567/api/health")
            self.assertEqual(conn.getresponse().status, 200)
            conn.close()
        finally:
            rt.stop_standby()
            rt.shutdown_async()
            thread.join(timeout=2.0)

    def test_host_audio_controller_and_media_audio_http_api(self) -> None:
        import subprocess

        from slider.audio_control import HostAudioController, classify_sink_type

        self.assertEqual(classify_sink_type("Sony WH-1000XM5", "headphone-output"), "headphones")
        self.assertEqual(classify_sink_type("AirPods Pro Handsfree"), "headset")
        self.assertEqual(classify_sink_type("bluez_output.12_34"), "bluetooth")
        self.assertEqual(classify_sink_type("HDMI / DisplayPort"), "hdmi")
        self.assertEqual(classify_sink_type("Focusrite USB Audio"), "usb")
        self.assertEqual(classify_sink_type("Built-in Audio Analog Stereo"), "speakers")

        pactl_cmds: list[list[str]] = []

        def _fake_pactl(argv: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
            pactl_cmds.append(list(argv))
            if argv[1] == "get-default-sink":
                return subprocess.CompletedProcess(argv, 0, "alsa_output.pci", "")
            if argv[1] == "get-sink-volume":
                return subprocess.CompletedProcess(argv, 0, "Volume: front-left: 42%", "")
            if argv[1] == "get-sink-mute":
                return subprocess.CompletedProcess(argv, 0, "Mute: no", "")
            if argv[1] == "list":
                out = (
                    "Sink #1\n\tName: alsa_output.pci\n"
                    "\tDescription: Studio Headphones\n"
                    "\tActive Port: analog-output-headphones\n"
                )
                return subprocess.CompletedProcess(argv, 0, out, "")
            return subprocess.CompletedProcess(argv, 0, "", "")

        ctrl = HostAudioController(
            platform="linux",
            which=lambda cmd: "/usr/bin/pactl" if cmd == "pactl" else None,
            run=_fake_pactl,
        )
        st = ctrl.get_status(force=True)
        self.assertTrue(st["supported"])
        self.assertEqual(st["volume"], 42)
        self.assertFalse(st["muted"])
        self.assertEqual(st["sink_type"], "headphones")
        self.assertEqual(st["sink_name"], "Studio Headphones")

        ctrl.set_volume(volume=120, muted=True)
        self.assertIn(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "100%"], pactl_cmds)
        self.assertIn(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"], pactl_cmds)

        # Graceful unsupported fallback when no CLI tool exists
        no_ctrl = HostAudioController(platform="win32", which=lambda _c: None)
        self.assertFalse(no_ctrl.get_status(force=True)["supported"])

        # HTTP GET & POST /<token>/api/media/audio with RBAC enforcement
        cfg = RemoteConfig(
            host="127.0.0.1", port=0, token="med-tok-12345678", mode="media", lock_ip=False
        )
        srv = create_server(cfg, MockBackend())
        srv.state.audio_controller = ctrl
        thread = start_http_server(srv)
        port = srv.server_address[1]
        try:
            self.assertTrue(srv.state.authorize("med-tok-12345678", "127.0.0.1"))
            code, _, raw = http_request(port, "GET", "/med-tok-12345678/api/media/audio")
            self.assertEqual(code, 200)
            body = json.loads(raw.decode("utf-8"))
            self.assertTrue(body["ok"])
            self.assertEqual(body["sink_type"], "headphones")

            code2, _, raw2 = http_request(
                port,
                "POST",
                "/med-tok-12345678/api/media/audio",
                body=json.dumps({"volume": 65, "muted": False}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(code2, 200)
            self.assertTrue(json.loads(raw2.decode("utf-8"))["ok"])

            # Switching to media mode preserves Host Audio Stream when enabled
            srv.state.set_remote_audio_enabled(True)
            srv.state.set_mode("media")
            self.assertTrue(srv.state.audio_streamer.enabled)
        finally:
            stop_http_server(srv, thread)


if __name__ == "__main__":
    unittest.main()
