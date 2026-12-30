"""Regression tests for the post-v2.7 comprehensive bug audit across Backend and Qt GUI."""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from slider.backends.mock import MockBackend
from slider.config import RemoteConfig
from slider.config_lint import KNOWN_TOP_LEVEL_KEYS
from slider.overlay import ScreenOverlayController
from slider.overlay_linux import _apply_overlay_command, _fit_content_rect, _resolve_gdk_monitor
from slider.presentation import PresentationState
from slider.server import create_server
from slider.state import ServerState
from slider.window_info import parse_hyprctl_activewindow
from slider.ws_handler import _process_ws_text_payload

_HAS_PYSIDE6 = importlib.util.find_spec("PySide6") is not None


class BackendAuditRegressionTests(unittest.TestCase):
    """Verify Backend Critical, High, and Medium audit fixes."""

    def test_request_shutdown_preserves_stop_event_when_entering_standby(self) -> None:
        cfg = RemoteConfig(token="standby-ok-tok", enable_preview=False, ephemeral=True)
        state = ServerState(cfg, MockBackend())
        try:
            called = threading.Event()
            state.shutdown_enters_standby = True
            state.on_shutdown_requested = called.set
            state.request_shutdown()
            self.assertTrue(called.wait(timeout=1.5))
            self.assertFalse(state.is_stopping())
        finally:
            state.close()

    def test_roaming_cookie_cannot_hijack_admin_or_ip_lock_after_dhcp_reuse(self) -> None:
        cfg = RemoteConfig(
            token="roam-sec-tok",
            lock_ip=False,
            admin_mode="first",
            enable_preview=False,
            ephemeral=True,
        )
        state = ServerState(cfg, MockBackend())
        try:
            # Admin A connects from 10.0.0.10; non-admin B connects from 10.0.0.20
            self.assertTrue(state.authorize("roam-sec-tok", "10.0.0.10"))
            self.assertTrue(state.authorize("roam-sec-tok", "10.0.0.20"))
            cookie_a = state.access.get_client_cookie_for_ip("10.0.0.10")
            cookie_b = state.access.get_client_cookie_for_ip("10.0.0.20")
            self.assertTrue(cookie_a and cookie_b and cookie_a != cookie_b)
            self.assertEqual(state.admin_policy.get_admin_ip(), "10.0.0.10")

            # Admin A roams onto 10.0.0.20 (DHCP reuse of B's old IP)
            self.assertTrue(
                state.authorize("roam-sec-tok", "10.0.0.20", cookie_header=f"slider_client={cookie_a}")
            )
            self.assertEqual(state.admin_policy.get_admin_ip(), "10.0.0.20")

            # Device B reconnects from 10.0.0.30 with its stale cookie_b -> MUST NOT hijack Admin!
            self.assertTrue(
                state.authorize("roam-sec-tok", "10.0.0.30", cookie_header=f"slider_client={cookie_b}")
            )
            self.assertEqual(state.admin_policy.get_admin_ip(), "10.0.0.20")
            self.assertNotEqual(state.get_client_role("10.0.0.30"), "admin")
        finally:
            state.close()

    def test_physical_monitor_count_counts_windows_primary_with_geometry(self) -> None:
        cfg = RemoteConfig(token="win-mon-tok", enable_preview=False, ephemeral=True)
        state = ServerState(cfg, MockBackend())
        try:
            state.list_monitors = lambda force_refresh=False: [  # type: ignore[method-assign]
                {"id": "auto", "label": "Auto"},
                {"id": "primary", "label": "Display 1", "width": 1920, "height": 1080, "primary": True},
                {
                    "id": "monitor:2",
                    "label": "Display 2",
                    "width": 1280,
                    "height": 1024,
                    "primary": False,
                },
            ]
            self.assertEqual(state.physical_monitor_count(), 2)
            self.assertTrue(state.allows_unfocused_presentation())
        finally:
            state.close()

    def test_visual_sync_grace_ignores_misidentified_third_slide(self) -> None:
        pres = PresentationState(total_slides=16)
        pres.current_slide = 12
        pres.apply_action("next")  # current_slide=13, pending 12 -> 13 within ADVANCE_GRACE_S
        # Misidentified slide #6 arriving during grace must be ignored!
        changed = pres._reconcile_observed_slide_locked(6)
        self.assertFalse(changed)
        self.assertEqual(pres.current_slide, 13)

    def test_overlay_dispatch_replays_newer_deltas_after_snapshot(self) -> None:
        pushed_states: list[dict[str, object]] = []
        pushed_deltas: list[dict[str, object]] = []
        fake_backend = MagicMock()
        fake_backend.push_state.side_effect = pushed_states.append
        fake_backend.push_delta.side_effect = pushed_deltas.append

        ctrl = ScreenOverlayController(enabled=True)
        ctrl._dispatch_pending_frame(
            fake_backend,
            {"strokes": [], "laser": {"active": False}, "strokes_version": 5},
            [
                {"op": "begin", "strokes_version": 5, "stroke": {"id": "old", "points": [[0.1, 0.1]]}},
                {"op": "begin", "strokes_version": 6, "stroke": {"id": "new", "points": [[0.2, 0.2]]}},
            ],
            None,
        )
        self.assertEqual(len(pushed_states), 1)
        self.assertEqual(len(pushed_deltas), 1)
        self.assertEqual(pushed_deltas[0]["stroke"]["id"], "new")  # type: ignore[index]

    def test_overlay_content_aspect_fitting_and_exact_monitor_match(self) -> None:
        from types import SimpleNamespace

        # 16:9 slide fitted inside 1280x1024 (5:4) projector -> centered 1280x720 (oy=152.0)
        ox, oy, cw, ch = _fit_content_rect(1280, 1024, 16.0 / 9.0)
        self.assertEqual((ox, oy, cw, ch), (0.0, 152.0, 1280, 720))

        st: dict[str, object] = {}
        _apply_overlay_command(st, json.dumps({"cmd": "aspect", "aspect": 1.7778}))
        self.assertAlmostEqual(float(st["content_aspect"]), 1.7778, places=4)  # type: ignore[arg-type]

        # Exact connector match beats substring ('DP-1' must not match 'DP-1-1')
        m0 = SimpleNamespace(
            get_model=lambda: "Dock",
            get_geometry=lambda: SimpleNamespace(x=0, y=0, width=1920, height=1080),
        )
        m1 = SimpleNamespace(
            get_model=lambda: "Proj",
            get_geometry=lambda: SimpleNamespace(x=1920, y=0, width=1280, height=1024),
        )
        scr = SimpleNamespace(get_monitor_plug_name=lambda i: ("DP-1-1", "DP-1")[i])
        disp = SimpleNamespace(
            get_n_monitors=lambda: 2,
            get_monitor=lambda i: (m0, m1)[i],
            get_primary_monitor=lambda: m0,
            get_default_screen=lambda: scr,
        )
        gdk = SimpleNamespace(Display=SimpleNamespace(get_default=lambda: disp))
        self.assertIs(_resolve_gdk_monitor(gdk, "DP-1"), m1)

    def test_ws_enforces_stage_handoff_lock_and_local_status_reports_counts(self) -> None:
        from slider.local_api import _build_local_status

        cfg = RemoteConfig(token="ws-handoff-tok", lock_ip=False, enable_preview=False, ephemeral=True)
        state = ServerState(cfg, MockBackend())
        state.set_qa_enabled(True)
        try:
            state.authorize("ws-handoff-tok", "10.0.0.1")
            state.authorize("ws-handoff-tok", "10.0.0.2")
            state.set_stage_handoff_enabled(True)
            state.request_stage_control("10.0.0.1")
            state.pass_stage_control("10.0.0.1", "10.0.0.1", is_admin=True)

            errs: list[dict[str, object]] = []
            _process_ws_text_payload(
                state,
                json.dumps({"t": "c", "b": "left"}).encode("utf-8"),
                client_ip="10.0.0.2",
                user_agent="Test",
                cookie_header="",
                last_mute_warn=0.0,
                send_json=errs.append,
            )
            self.assertTrue(any("Stage control" in str(e.get("error", "")) for e in errs))

            # Local status must report real online client count and pending Q&A count
            state.set_qa_moderation(True)
            state.submit_qa_question("Need mic check?", author="Bob", client_id="10.0.0.2")
            st = _build_local_status(state)
            self.assertEqual(st["qa_pending"], 1)
            self.assertIn("auto_title_mode", KNOWN_TOP_LEVEL_KEYS)
        finally:
            state.close()

    def test_media_invalid_json_returns_400_and_copresenter_clear_slide_is_scoped(self) -> None:
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="med-val-tok",
            lock_ip=False,
            enable_preview=False,
            ephemeral=True,
        )
        srv = create_server(cfg, MockBackend())
        state = srv.state
        state.authorize("med-val-tok", "127.0.0.1")
        state.authorize("med-val-tok", "10.0.0.9")
        state.set_client_paint_enabled(True)
        # Non-admin draws on slide 1 and slide 2, then clears ONLY slide 1
        state.handle_annotation_action(
            {"op": "begin", "id": "p1", "slide_key": "1:1", "points": [[0.2, 0.2]]},
            client_ip="10.0.0.9",
        )
        state.handle_annotation_action(
            {"op": "begin", "id": "p2", "slide_key": "1:2", "points": [[0.3, 0.3]]},
            client_ip="10.0.0.9",
        )
        state.handle_annotation_action(
            {"op": "clear_slide", "slide_key": "1:1"},
            client_ip="10.0.0.9",
        )
        self.assertEqual(len(state.annotations.snapshot("1:1")["strokes"]), 0)
        self.assertEqual(len(state.annotations.snapshot("1:2")["strokes"]), 1)

        # Disabled Q&A rejects delete_own
        state.set_qa_enabled(True)
        q = state.submit_qa_question("Hello?", author="A", client_id="10.0.0.9")
        state.set_qa_enabled(False)
        with self.assertRaises(PermissionError):
            state.qa.delete_own(str(q["id"]), client_id="10.0.0.9")

        # HTTP /api/media invalid JSON & NaN volume return 400 cleanly (never hang/500)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                conn.request(
                    "POST",
                    "/med-val-tok/api/media",
                    body=b"{bad",
                    headers={"Content-Type": "application/json"},
                )
                r1 = conn.getresponse()
                r1.read()
                self.assertEqual(r1.status, 400)

                conn.request(
                    "POST",
                    "/med-val-tok/api/media/audio",
                    body=b'{"volume": NaN}',
                    headers={"Content-Type": "application/json"},
                )
                r2 = conn.getresponse()
                r2.read()
                self.assertEqual(r2.status, 400)
            finally:
                conn.close()
        finally:
            srv.shutdown()
            srv.server_close()
            state.close()

    def test_hyprland_activewindow_populates_output_name(self) -> None:
        raw = json.dumps(
            {
                "address": "0x123",
                "title": "Presenting: Deck",
                "class": "libreoffice-impress",
                "fullscreen": True,
                "monitor": 1,
                "at": [1920, 0],
                "size": [1280, 1024],
            }
        )
        win = parse_hyprctl_activewindow(raw, monitor_map={0: "eDP-1", 1: "HDMI-A-1"})
        assert win is not None
        self.assertEqual(win.output_name, "HDMI-A-1")

    def test_roaming_with_active_sse_does_not_create_ghost_client_and_updates_caller_ip(self) -> None:
        cfg = RemoteConfig(token="roam-ghost-tok", lock_ip=True, enable_preview=False, ephemeral=True)
        state = ServerState(cfg, MockBackend())
        try:
            self.assertTrue(state.authorize("roam-ghost-tok", "192.168.0.112", user_agent="Chrome"))
            orig_name = state.get_client_display_name("192.168.0.112")
            cookie = state.get_client_cookie_for_ip("192.168.0.112")
            self.assertTrue(cookie)

            # Simulate an active SSE stream on the old IP before Wi-Fi/DHCP roam.
            sub = state.event_bus.subscribe()
            state.register_sse(sub, "192.168.0.112")

            # Client roams to new IP carrying its HttpOnly cookie.
            self.assertTrue(
                state.authorize(
                    "roam-ghost-tok",
                    "192.168.0.124",
                    user_agent="Chrome",
                    cookie_header=f"slider_client={cookie}",
                )
            )
            # Delayed cleanup on the old SSE thread must NOT resurrect 192.168.0.112 as a ghost client!
            state.unregister_sse(sub)

            snap = state.get_admin_snapshot(caller_ip="192.168.0.124")
            self.assertEqual(snap.get("client_ip"), "192.168.0.124")
            ips = [c["ip"] for c in snap["clients"]]
            self.assertEqual(ips, ["192.168.0.124"])
            self.assertEqual(snap["clients"][0]["display_name"], orig_name)
            self.assertEqual(snap["clients"][0]["role"], "admin")
        finally:
            state.close()

    def test_letterboxed_slideshow_visual_match_ignores_editor_crops_and_similar_slide_hijack(
        self,
    ) -> None:
        from pathlib import Path
        import tempfile

        from slider.deck_parsers import PresentationDeck, SlideInfo
        from slider.preview import compute_capture_signatures, encode_rgb24_bmp

        def _make_slide_bmp(w: int, h: int, dark_box: tuple[int, int, int, int]) -> bytes:
            # Bottom-up BGR rows for encode_rgb24_bmp
            x0, y0, x1, y1 = dark_box
            row_bytes = bytearray()
            for y_bottom in range(h):
                y_top = h - 1 - y_bottom
                for x in range(w):
                    v = 30 if (x0 <= x < x1 and y0 <= y_top < y1) else 235
                    row_bytes.extend((v, v, v))
            return encode_rgb24_bmp(w, h, bytes(row_bytes))

        # Two 16:9 slides (64x36) with distinct dark quadrants.
        s1_bmp = _make_slide_bmp(64, 36, (4, 4, 28, 16))
        s2_bmp = _make_slide_bmp(64, 36, (34, 18, 60, 32))

        # Letterboxed 5:4 (64x52) capture of Slide 2 with 8px solid black bars top & bottom.
        cap_rows = bytearray()
        for y_bottom in range(52):
            y_top = 51 - y_bottom
            in_bar = y_top < 8 or y_top >= 44
            for x in range(64):
                if in_bar:
                    v = 0
                else:
                    sy = y_top - 8
                    v = 30 if (34 <= x < 60 and 18 <= sy < 32) else 235
                cap_rows.extend((v, v, v))
        cap_bmp = encode_rgb24_bmp(64, 52, bytes(cap_rows))

        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "s1.bmp"
            p2 = Path(tmp) / "s2.bmp"
            p1.write_bytes(s1_bmp)
            p2.write_bytes(s2_bmp)
            deck = PresentationDeck(
                source_path=Path(tmp) / "Demo.odp",
                deck_type="odp",
                slides=[
                    SlideInfo(number=1, title="One", thumbnail_path=p1),
                    SlideInfo(number=2, title="Two", thumbnail_path=p2),
                ],
                thumbs_ready=True,
            )
            pres = PresentationState(deck=deck, auto_discover=False)
            pres.current_slide = 1
            pres.mark_visual_sync_needed()

            cap_sigs = compute_capture_signatures(cap_bmp, "image/bmp", content_aspect=64.0 / 36.0)
            assert cap_sigs is not None
            self.assertIsNotNone(cap_sigs.fitted_full)
            matched = pres.identify_slide_from_image(
                cap_bmp, "image/bmp", capture_sigs=cap_sigs, is_slideshow=True
            )
            self.assertEqual(matched, 2)
            self.assertEqual(pres.current_slide, 2)

    def test_qa_declined_question_cannot_be_marked_answered_or_pinned(self) -> None:
        from slider.qa import QaInbox

        inbox = QaInbox(enabled=True, moderation_required=True)
        q = inbox.submit("Can we ship early?", author="Bob", client_id="10.0.0.5")
        qid = str(q["id"])
        declined = inbox.moderate(qid, action="decline")
        assert declined is not None
        self.assertEqual(declined["status"], "declined")
        self.assertFalse(declined["answered"])
        with self.assertRaises(ValueError):
            inbox.moderate(qid, action="answer")
        with self.assertRaises(ValueError):
            inbox.moderate(qid, action="star")
        # Approving re-enables answering cleanly
        approved = inbox.moderate(qid, action="approve")
        assert approved is not None
        self.assertEqual(approved["status"], "approved")
        answered = inbox.moderate(qid, action="answer")
        assert answered is not None
        self.assertTrue(answered["answered"])

    def test_custom_and_auto_tab_title_update_live_snapshot_and_sse(self) -> None:
        cfg = RemoteConfig(token="title-tok", enable_preview=False, ephemeral=True)
        state = ServerState(cfg, MockBackend())
        sub = state.event_bus.subscribe()
        try:
            state.set_auto_title_mode("custom", custom_title="Q3 Keynote")
            pub = state.get_public_config()
            self.assertEqual(pub["auto_title_mode"], "custom")
            self.assertEqual(pub["title"], "Q3 Keynote")
            snap = state.get_admin_snapshot()
            self.assertEqual(snap["auto_title_mode"], "custom")
            self.assertEqual(snap["title"], "Q3 Keynote")

            events = []
            while True:
                try:
                    events.append(sub.get(timeout=0.05))
                except Exception:
                    break
            cfg_events = [e for e in events if e is not None and e.event == "config"]
            self.assertTrue(
                any(
                    e.data.get("auto_title_mode") == "custom" and e.data.get("title") == "Q3 Keynote"
                    for e in cfg_events
                )
            )
            state.set_auto_title_mode("deck")
            self.assertEqual(state.get_public_config()["auto_title_mode"], "deck")
            self.assertEqual(state.get_public_config()["title"], "Presentation Remote")
        finally:
            sub.close()
            state.close()

    def test_role_links_and_one_use_invites_never_downgrade_higher_or_peer_roles(self) -> None:
        cfg = RemoteConfig(token="role-mono-tok", lock_ip=False, enable_preview=False, ephemeral=True)
        state = ServerState(cfg, MockBackend())
        try:
            codes = state.get_role_invite_codes()
            # 1. Admin joins first, then opens moderator/presenter/viewer role links AND a viewer 1-use invite
            self.assertTrue(state.authorize("role-mono-tok", "10.0.1.1"))
            self.assertEqual(state.get_client_role("10.0.1.1"), "admin")
            for role_name in ("moderator", "presenter", "viewer"):
                self.assertTrue(
                    state.authorize("role-mono-tok", "10.0.1.1", role_invite_code=codes[role_name])
                )
                self.assertEqual(state.get_client_role("10.0.1.1"), "admin")
                self.assertTrue(state.is_admin_request("10.0.1.1"))

            inv_v = state.create_short_lived_invite(role="viewer", max_uses=2)
            state.redeem_short_lived_invite(inv_v.token, "10.0.1.1")
            self.assertEqual(state.get_client_role("10.0.1.1"), "admin")

            # 2. Presenter and Moderator stay in their role when visiting lower/peer role links
            self.assertTrue(
                state.authorize("role-mono-tok", "10.0.1.2", role_invite_code=codes["presenter"])
            )
            self.assertEqual(state.get_client_role("10.0.1.2"), "presenter")
            self.assertTrue(
                state.authorize("role-mono-tok", "10.0.1.2", role_invite_code=codes["viewer"])
            )
            self.assertEqual(state.get_client_role("10.0.1.2"), "presenter")
            self.assertTrue(
                state.authorize("role-mono-tok", "10.0.1.2", role_invite_code=codes["moderator"])
            )
            self.assertEqual(state.get_client_role("10.0.1.2"), "presenter")

            self.assertTrue(
                state.authorize("role-mono-tok", "10.0.1.3", role_invite_code=codes["moderator"])
            )
            self.assertEqual(state.get_client_role("10.0.1.3"), "moderator")
            self.assertTrue(
                state.authorize("role-mono-tok", "10.0.1.3", role_invite_code=codes["viewer"])
            )
            self.assertEqual(state.get_client_role("10.0.1.3"), "moderator")
            self.assertTrue(
                state.authorize("role-mono-tok", "10.0.1.3", role_invite_code=codes["presenter"])
            )
            self.assertEqual(state.get_client_role("10.0.1.3"), "moderator")

            # 3. Viewer can still upgrade via a Moderator link, and Host can still demote explicitly
            self.assertTrue(
                state.authorize("role-mono-tok", "10.0.1.4", role_invite_code=codes["viewer"])
            )
            self.assertEqual(state.get_client_role("10.0.1.4"), "viewer")
            self.assertTrue(
                state.authorize("role-mono-tok", "10.0.1.4", role_invite_code=codes["moderator"])
            )
            self.assertEqual(state.get_client_role("10.0.1.4"), "moderator")
            state.set_client_role("10.0.1.4", "viewer", caller_is_host=True)
            self.assertEqual(state.get_client_role("10.0.1.4"), "viewer")

            # 4. Banned cookie cannot redeem a 1-use invite from a new IP (and does not burn it)
            bad_cookie = state.get_client_cookie_for_ip("10.0.1.4")
            self.assertTrue(bad_cookie)
            state.set_client_banned("10.0.1.4", True)
            fresh_inv = state.create_short_lived_invite(role="presenter", max_uses=1)
            with self.assertRaises(PermissionError):
                state.redeem_short_lived_invite(
                    fresh_inv.token, "10.0.1.99", cookie_header=f"slider_client={bad_cookie}"
                )
            # Clean device can still redeem that unburned 1-use invite
            state.redeem_short_lived_invite(fresh_inv.token, "10.0.1.50")
            self.assertEqual(state.get_client_role("10.0.1.50"), "presenter")
        finally:
            state.close()

    def test_token_rotation_grace_kick_reset_admin_and_clear_session_data(self) -> None:
        clock_now = [1000.0]
        cfg = RemoteConfig(
            token="init-rot-tok", lock_ip=False, enable_preview=False, ephemeral=True, join_pin="1234"
        )
        state = ServerState(cfg, MockBackend())
        state.join_security._clock = lambda: clock_now[0]
        try:
            state.verify_join_pin("10.0.2.1", "1234")
            state.verify_join_pin("10.0.2.2", "1234")
            self.assertTrue(state.authorize("init-rot-tok", "10.0.2.1"))
            self.assertTrue(state.authorize("init-rot-tok", "10.0.2.2"))
            self.assertEqual(state.get_client_role("10.0.2.1"), "admin")

            # 1. Rotate with 60s grace: old token valid at +10s, invalid at +61s, new token valid
            rot1 = state.rotate_session_token(
                grace_seconds=60.0, kick_guests=False, caller_ip="10.0.2.1"
            )
            new_tok1 = rot1["new_base_path"].lstrip("/")
            self.assertEqual(rot1["grace_seconds"], 60)
            clock_now[0] += 10.0
            self.assertEqual(state.join_security.validate_url_token("init-rot-tok")[0], "grace")
            self.assertEqual(state.join_security.validate_url_token(new_tok1)[0], "current")
            clock_now[0] += 55.0
            self.assertEqual(state.join_security.validate_url_token("init-rot-tok")[0], "invalid")

            # 2. Rotate with kick_guests=True: grace=0, non-admin kicked & PIN-revoked, Admin stays
            rot2 = state.rotate_session_token(grace_seconds=60.0, kick_guests=True, caller_ip="10.0.2.1")
            new_tok2 = rot2["new_base_path"].lstrip("/")
            self.assertEqual(rot2["grace_seconds"], 0)
            self.assertEqual(rot2["kicked_guests"], 1)
            self.assertEqual(state.join_security.validate_url_token(new_tok1)[0], "invalid")
            self.assertTrue(state.is_pin_verified("10.0.2.1"))
            self.assertFalse(state.is_pin_verified("10.0.2.2"))

            # 3. Reset Admin: previous Admin loses claim, old admin code invalidated, new device claims Admin
            old_admin_code = state.get_role_invite_codes()["admin"]
            prev = state.reset_admin_claim()
            self.assertEqual(prev, "10.0.2.1")
            self.assertFalse(state.is_admin_request("10.0.2.1"))
            self.assertIsNone(state.resolve_role_invite_code(old_admin_code))
            new_admin_code = state.get_role_invite_codes()["admin"]
            state.verify_join_pin("10.0.2.3", "1234")
            self.assertTrue(state.authorize(new_tok2, "10.0.2.3", role_invite_code=new_admin_code))
            self.assertTrue(state.is_admin_request("10.0.2.3"))

            # 4. Clear Session Data wipes Q&A, strokes, logs, moderation log but keeps clients & URL
            state.set_qa_enabled(True)
            state.submit_qa_question("Keep clients?", author="Host", client_id="10.0.2.3")
            state.handle_annotation_action(
                {"op": "begin", "id": "s1", "slide_key": "1:1", "points": [[0.2, 0.2]]},
                client_ip="10.0.2.3",
            )
            res = state.purge_session_data(reason="test-clear")
            self.assertEqual(res["qa"], 1)
            self.assertEqual(res["strokes"], 1)
            self.assertEqual(len(state.qa.snapshot(include_pending=True)["items"]), 0)
            self.assertEqual(len(state.annotations.snapshot("1:1")["strokes"]), 0)
            self.assertEqual(state.config.token, new_tok2)
            self.assertTrue(state.is_admin_request("10.0.2.3"))
        finally:
            state.close()


@unittest.skipUnless(_HAS_PYSIDE6, "PySide6 is not installed")
class QtGuiAuditRegressionTests(unittest.TestCase):
    """Verify Qt GUI Critical and High audit fixes."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtWidgets

        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_submenu_action_triggers_and_sanitized_export_redacts_secrets(self) -> None:
        from PySide6 import QtGui, QtWidgets

        from slider.qt_gui.bridge import build_config_from_gui_options, sanitize_snapshot_for_export
        from slider.qt_gui.theme import get_theme
        from slider.qt_gui.widgets import _AnimatedMenuOverlay

        dark_theme = get_theme("dark")
        # 1. Submenu click must fire act.trigger (not get dropped by parent close!)
        triggered: list[str] = []
        parent_menu = QtWidgets.QMenu()
        sub_menu = parent_menu.addMenu("Theme")
        act = QtGui.QAction("Dark", sub_menu)
        act.triggered.connect(lambda: triggered.append("dark"))
        sub_menu.addAction(act)

        host_win = QtWidgets.QWidget()
        parent_ov = _AnimatedMenuOverlay(
            parent_menu, host_win, tokens=dark_theme, reduced_motion=True, font=host_win.font()
        )
        sub_ov = _AnimatedMenuOverlay(
            sub_menu, host_win, tokens=dark_theme, reduced_motion=True, font=host_win.font()
        )
        parent_ov._all_submenus.append(sub_ov)
        sub_ov.actionExecuted.connect(lambda: parent_ov.close_animated(animate=False))
        sub_ov._on_action_clicked(act)
        self.assertEqual(triggered, ["dark"])

        # 2. Sanitized export redacts URLs, role links, PIN, and invite tokens
        redacted = sanitize_snapshot_for_export(
            {
                "token": "secret-tok",
                "invite_url": "https://1.2.3.4:41458/secret-tok/",
                "mdns_url": "https://slider.local:41458/secret-tok/",
                "role_links": {"admin": "https://1.2.3.4/secret-tok/admin"},
                "security": {
                    "pin": {"enabled": True, "pin": "DEMO12"},
                    "join_pin": "DEMO12",
                    "invites": [{"id": "i1", "role": "presenter", "token": "one-use-secret"}],
                },
            }
        )
        dumped = json.dumps(redacted)
        self.assertNotIn("secret-tok", dumped)
        self.assertNotIn("DEMO12", dumped)
        self.assertNotIn("one-use-secret", dumped)

        # 3. Alphanumeric Join PIN is accepted by Settings config builder
        cfg = build_config_from_gui_options(join_pin="DEMO12", mode="presentation")
        self.assertEqual(cfg.join_pin, "DEMO12")

        # 4. Solid green tray icon client badge renders bright green fill + crisp dark numerals
        from slider.qt_gui.icons import build_qt_tray_icon

        icon = build_qt_tray_icon(64, client_count=3, is_online=True, status="online")
        img = icon.pixmap(64, 64).toImage()
        self.assertFalse(icon.isNull())
        bright_green = 0
        dark_numeral = 0
        for x in range(32, 62):
            for y in range(32, 62):
                c = img.pixelColor(x, y)
                if c.green() > 160 and c.red() < 80 and c.blue() < 120:
                    bright_green += 1
                elif c.red() < 35 and c.green() < 35 and c.blue() < 45:
                    dark_numeral += 1
        self.assertGreater(bright_green, 200, "expected solid vivid green badge fill")
        self.assertGreater(dark_numeral, 25, "expected crisp dark numeral pixels on green badge")

        # 5. ClientsTrustPage hides Trusted MACs in Simple layout and shows it only in Advanced layout
        from slider.qt_gui.animations import MotionConfig
        from slider.qt_gui.page_clients import ClientsTrustPage

        page = ClientsTrustPage(
            lambda: None,  # type: ignore[arg-type,return-value]
            MotionConfig(reduce_motion=True),
            dark_theme,
            None,
            lambda _m, _t="info": None,
            lambda: None,
            ui_profile="simple",
        )
        self.assertTrue(page._trusted_card.isHidden())
        self.assertTrue(page._filter_buttons["trusted"].isHidden())
        page.set_ui_profile("advanced")
        self.assertFalse(page._trusted_card.isHidden())
        self.assertFalse(page._filter_buttons["trusted"].isHidden())
        page.set_ui_profile("simple")
        self.assertTrue(page._trusted_card.isHidden())
        self.assertTrue(page._filter_buttons["trusted"].isHidden())

        # 6. SessionHomePage shows Automatic QR hint button and Admin-claimed warning banner
        from slider.qt_gui.page_session import SessionHomePage

        home = SessionHomePage(
            lambda: None,  # type: ignore[arg-type,return-value]
            MotionConfig(reduce_motion=True),
            dark_theme,
            None,
            lambda _m, _t="info": None,
            lambda: None,
            lambda: None,
            lambda: None,
        )
        home._monitors_loaded = True
        self.assertIsNotNone(home._qr_role_help_btn)
        home.refresh(
            {"mode": "presentation", "lock_ip": False, "admin_claimed": True, "admin_ip": "10.0.0.5"},
            {"remote": "https://1.2.3.4/tok/", "admin": "https://1.2.3.4/tok/join/adm"},
        )
        home.select_qr_role("admin")
        self.assertFalse(home._admin_claimed_banner.isHidden())
        home.refresh(
            {"mode": "presentation", "lock_ip": False, "admin_claimed": False, "admin_ip": ""},
            {"remote": "https://1.2.3.4/tok/", "admin": "https://1.2.3.4/tok/join/adm"},
        )
        self.assertTrue(home._admin_claimed_banner.isHidden())


if __name__ == "__main__":
    unittest.main()
