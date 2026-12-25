"""Unit and integration tests for RBAC, stage handoff, reactions, Q&A QoL, overtime, laser trails, mDNS conflict, privacy guard, telemetry, config lint/migrate, and CLI completions."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _server_helpers import ServerTestBase, start_http_server, stop_http_server
from slider.annotations import AnnotationState
from slider.backends.mock import MockBackend
from slider.cli import main as cli_main
from slider.cli_completions import SUPPORTED_SHELLS, generate_completion
from slider.client_access import ClientAccessManager, role_capabilities
from slider.client_info import ClientResolver
from slider.config import RemoteConfig
from slider.config_lint import CONFIG_SCHEMA_VERSION, lint_config_file, migrate_config_file
from slider.mdns import MdnsResponder, build_mdns_response
from slider.presence import PresenceHub
from slider.preview import PreviewCache
from slider.privacy_guard import PrivacyGuardController
from slider.qa import QaInbox, QaRateLimitError
from slider.reactions import ReactionHub, ReactionRateLimitError
from slider.rehearsal import RehearsalTracker
from slider.server import create_server
from slider.stage_handoff import StageHandoffManager
from slider.telemetry import TelemetryTracker


class StageInteractivityUnitTests(unittest.TestCase):
    def test_role_capabilities_matrix_and_timed_mute_ban_expiry(self) -> None:
        self.assertTrue(role_capabilities("admin")["can_manage_server"])
        self.assertFalse(role_capabilities("moderator")["can_manage_server"])
        self.assertTrue(role_capabilities("moderator")["can_moderate_qa"])
        self.assertFalse(role_capabilities("moderator")["can_wipe_paint"])
        self.assertFalse(
            role_capabilities("moderator", moderator_can_moderate_clients=True)["can_moderate_clients"]
        )
        self.assertFalse(
            role_capabilities("moderator", moderator_can_moderate_clients=False)["can_moderate_clients"]
        )
        self.assertTrue(role_capabilities("presenter")["can_control_stage"])
        self.assertFalse(role_capabilities("viewer")["can_control_stage"])
        self.assertFalse(role_capabilities("viewer")["can_view_notes"])
        self.assertTrue(role_capabilities("viewer")["can_use_qa"])

        now = [100.0]
        import threading

        from slider.admin_policy import AdminAuthPolicy

        cfg = RemoteConfig(host="127.0.0.1", port=0, token="tok1234567890", lock_ip=False)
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
        self.assertTrue(mgr.authorize("tok1234567890", "198.51.100.1"))  # admin
        self.assertTrue(mgr.authorize("tok1234567890", "198.51.100.2"))  # presenter
        mgr.set_client_muted("198.51.100.2", True, duration_s=120)
        self.assertTrue(mgr.is_client_muted("198.51.100.2"))
        _mods, _views, mute_rem, _ban_rem, _del = mgr.snapshot_role_and_timers()
        self.assertGreaterEqual(mute_rem["198.51.100.2"], 119)

        now[0] += 121.0
        self.assertFalse(mgr.is_client_muted("198.51.100.2"))

        mgr.set_client_banned("198.51.100.2", True, duration_s=300)
        self.assertFalse(mgr.authorize("tok1234567890", "198.51.100.2"))
        now[0] += 301.0
        self.assertTrue(mgr.authorize("tok1234567890", "198.51.100.2"))

    def test_stage_handoff_queue_pass_and_next_speaker(self) -> None:
        mgr = StageHandoffManager()
        self.assertFalse(mgr.enabled)
        with self.assertRaises(PermissionError):
            mgr.request_control("10.0.0.2", "Alice")

        mgr.set_enabled(True)
        snap = mgr.request_control("10.0.0.2", "Alice", note="Demo part")
        self.assertEqual(snap["next_name"], "Alice")
        self.assertEqual(len(snap["queue"]), 1)

        mgr.request_control("10.0.0.3", "Bob")
        snap = mgr.pass_control("127.0.0.1", "10.0.0.2", is_admin=True)
        self.assertEqual(snap["active_ip"], "10.0.0.2")
        self.assertEqual(snap["next_ip"], "10.0.0.3")
        self.assertEqual(len(snap["queue"]), 1)

        # Stage-lock blocks other non-admin presenters while Alice holds the stage, but Admin retains override
        self.assertEqual(mgr.blocking_holder_name("10.0.0.3", is_admin=False), "Alice")
        self.assertIsNone(mgr.blocking_holder_name("10.0.0.2", is_admin=False))
        self.assertIsNone(mgr.blocking_holder_name("10.0.0.3", is_admin=True))

        # Cannot pass control to yourself as non-admin
        with self.assertRaises(ValueError):
            mgr.pass_control("10.0.0.2", "10.0.0.2", is_admin=False)

        with self.assertRaises(PermissionError):
            mgr.pass_control("10.0.0.99", "10.0.0.3", is_admin=False)

        snap = mgr.pass_control("10.0.0.2", "10.0.0.3", is_admin=False)
        self.assertEqual(snap["active_ip"], "10.0.0.3")
        self.assertEqual(snap["queue"], [])

    def test_reactions_decay_and_role_rate_limits(self) -> None:
        now = [10.0]
        hub = ReactionHub(
            enabled=True, ttl_s=15.0, clock=lambda: now[0], wall_clock=lambda: 1000.0 + now[0]
        )
        # Default ReactionHub starts disabled (opt-in)
        self.assertFalse(ReactionHub().enabled)
        snap = hub.send("thumbs_up", client_id="c1", role="viewer")
        self.assertEqual(snap["counts"]["thumbs_up"], 1)
        with self.assertRaises(ReactionRateLimitError):
            hub.send("speed_up", client_id="c1", role="viewer")

        now[0] += 2.5
        snap = hub.send("speed_up", client_id="c1", role="viewer")
        self.assertEqual(snap["counts"]["speed_up"], 1)
        self.assertEqual(snap["total"], 2)

        now[0] += 20.0
        snap = hub.snapshot()
        self.assertEqual(snap["total"], 0)

    def test_qa_qol_tags_sort_merge_and_anonymous_to_moderators(self) -> None:
        now = [0.0]
        qa = QaInbox(
            enabled=True,
            anonymous_to_moderators=True,
            clock=lambda: now[0],
            wall_clock=lambda: 1700000000.0 + now[0],
        )
        q1 = qa.submit("How does #security work?", client_id="u1", author="Alice", slide_num=3)
        now[0] += 15.0
        q2 = qa.submit("Security question #tls", client_id="u2", author="Bob", slide_num=4)
        qa.upvote(q2["id"], client_id="u3")

        # Moderator sees Anonymous; admin sees real author
        mod_snap = qa.snapshot(include_pending=True, is_admin=False, sort="votes")
        self.assertEqual(mod_snap["items"][0]["id"], q2["id"])
        self.assertEqual(mod_snap["items"][0]["author"], "Anonymous")
        self.assertNotIn("client_id", mod_snap["items"][0])

        newest_snap = qa.snapshot(include_pending=True, is_admin=True, sort="newest", tag="security")
        self.assertEqual(len(newest_snap["items"]), 1)
        self.assertEqual(newest_snap["items"][0]["author"], "Alice")

        merged = qa.merge(q1["id"], q2["id"])
        self.assertEqual(merged["merged_count"], 1)
        self.assertEqual(merged["upvotes"], 3)
        self.assertIn("security", merged["tags"])
        self.assertIn("tls", merged["tags"])

        # Per-role cooldown: viewer gets 429 within 10s, moderator allowed after 2.1s
        with self.assertRaises(QaRateLimitError):
            qa.submit("Another?", client_id="u2", role="viewer")
        now[0] += 2.5
        q3 = qa.submit("Mod note", client_id="u2", role="moderator")
        self.assertEqual(q3["text"], "Mod note")

    def test_rehearsal_countdown_overtime_soft_warn_and_qa_freeze(self) -> None:
        now = [0.0]
        trk = RehearsalTracker(enabled=True, target_minutes=2.0, clock=lambda: now[0])
        trk.set_slide_warn_seconds(30.0)
        trk.set_wrap_up_seconds(45.0)
        trk.set_freeze_during_qa(True)

        now[0] += 80.0
        s1 = trk.snapshot()
        self.assertEqual(s1["remaining_s"], 40.0)
        self.assertTrue(s1["wrap_up"])
        self.assertTrue(s1["slide_over_warn"])
        self.assertFalse(s1["is_overtime"])

        # Freeze during Q&A pauses accumulation without marking manual pause
        trk.set_qa_frozen(True)
        now[0] += 100.0
        s_frozen = trk.snapshot()
        self.assertEqual(s_frozen["elapsed_s"], 80.0)
        self.assertTrue(s_frozen["qa_frozen"])

        trk.set_qa_frozen(False)
        now[0] += 60.0
        s_over = trk.snapshot()
        self.assertTrue(s_over["is_overtime"])
        self.assertEqual(s_over["overtime_s"], 20.0)

    def test_per_user_laser_tuning_without_trails(self) -> None:
        now = [1.0]
        ann = AnnotationState(clock=lambda: now[0])
        ann.set_laser(active=True, x=0.2, y=0.2, color="#22c55e", size=1.5, client_id="u1")
        now[0] += 0.1
        res = ann.set_laser(active=True, x=0.4, y=0.5, client_id="u1")
        self.assertEqual(res["color"], "#22c55e")
        self.assertEqual(res["size"], 1.5)
        self.assertNotIn("trail", res)
        snap = ann.snapshot()
        self.assertEqual(len(snap["lasers"]), 1)

    def test_mdns_rfc6762_collision_detection_and_rename(self) -> None:
        resp = MdnsResponder(name="slider", ipv4="192.168.1.10", port=41458, use_avahi=False)
        peer_pkt = build_mdns_response(
            hostname="slider",
            instance_name="Slider (slider)",
            service_type="_http._tcp.local.",
            ipv4="192.168.1.99",
            port=41458,
            txt_entries=("path=/",),
            ttl=120,
        )
        self.assertEqual(resp.detect_conflict_in_packet(peer_pkt), "192.168.1.99")
        own_pkt = resp.build_announcement(ttl=120)
        self.assertIsNone(resp.detect_conflict_in_packet(own_pkt))

        renamed: list[str] = []
        resp.set_hostname_callback(renamed.append)
        new_host = resp.resolve_name_conflict("192.168.1.99")
        self.assertEqual(new_host, "slider-2.local")
        self.assertEqual(renamed, ["slider-2.local"])
        self.assertEqual(resp.status_dict()["conflict_count"], 1)

    def test_privacy_guard_apply_and_restore(self) -> None:
        calls: list[list[str]] = []

        def fake_run(argv: list[str], timeout: float = 2.0) -> MagicMock:
            calls.append(list(argv))
            return MagicMock(returncode=0, stdout="", stderr="")

        pg = PrivacyGuardController(
            platform="linux",
            which=lambda name: f"/usr/bin/{name}" if name in ("wpctl", "makoctl") else None,
            run=fake_run,
        )
        st = pg.set_guardrails(mute_audio=True, dnd=True)
        self.assertTrue(st["audio_muted"])
        self.assertTrue(st["dnd_active"])
        pg.restore()
        self.assertFalse(pg.status_dict()["audio_muted"])
        self.assertFalse(pg.status_dict()["dnd_active"])
        self.assertEqual(len(calls), 4)

    def test_telemetry_percentiles_and_config_lint_migrate_and_completions(self) -> None:
        tel = TelemetryTracker()
        for ms in (5.0, 10.0, 15.0, 20.0, 100.0):
            tel.record_rtt(ms, transport="ws")
        tel.record_client_report(dropped_frames=2, fallback=True, reconnect=True)
        snap = tel.snapshot(queue_metrics={"frames_sent": 98, "dropped_frames": 2, "queue_depth": 1})
        self.assertEqual(snap["rtt_ms"]["p50"], 15.0)
        self.assertEqual(snap["dropped_frames"], 4)
        self.assertEqual(snap["ws_fallbacks"], 1)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "legacy.toml"
            cfg_path.write_text(
                'profile = "remote"\nip_lock = false\njoin_policy = "allow"\n', encoding="utf-8"
            )
            report = lint_config_file(cfg_path)
            self.assertTrue(report.ok)
            self.assertGreaterEqual(len(report.warnings), 3)
            self.assertTrue(any(d.key == "profile" and d.line == 1 for d in report.warnings))

            dry = migrate_config_file(cfg_path, dry_run=True)
            self.assertTrue(dry["changed"])
            self.assertIn('mode = "remote"', dry["diff"])
            self.assertIsNone(dry["backup_path"])

            applied = migrate_config_file(cfg_path, dry_run=False)
            self.assertTrue(Path(applied["backup_path"]).is_file())
            post_report = lint_config_file(cfg_path)
            self.assertEqual(post_report.schema_version, CONFIG_SCHEMA_VERSION)
            self.assertFalse(any(d.key == "profile" for d in post_report.warnings))

            self.assertEqual(cli_main(["config", "lint", str(cfg_path)]), 0)

        for sh in SUPPORTED_SHELLS:
            script = generate_completion(sh)
            self.assertIn("mode", script)
            self.assertIn("completions", script)


class StageInteractivityHttpTests(ServerTestBase):
    def setUp(self) -> None:
        self.token = "m2token1234567890"
        self.backend = MockBackend()
        self.config = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token=self.token,
            mode="presentation",
            lock_ip=False,
            qa_enabled=True,
        )
        self.server = create_server(
            self.config,
            self.backend,
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        self.port = self.server.server_address[1]
        self.thread = start_http_server(self.server)

    def tearDown(self) -> None:
        stop_http_server(self.server, self.thread)

    def test_deep_links_role_invites_reactions_handoff_and_diagnostics(self) -> None:
        # 1. Deep-link SPA views serve HTML cleanly
        for path in ("qa", "confidence", "captions"):
            st, _hdrs, body = self._request("GET", f"/{self.token}/{path}")
            self.assertEqual(st, 200)
            self.assertIn(b"<!DOCTYPE html>", body)

        # 2. Admin Invite returns presets + role invite links & renders QR
        st, _hdrs, raw = self._request("GET", f"/{self.token}/api/admin/invite?role=moderator")
        self.assertEqual(st, 200)
        inv = json.loads(raw)
        self.assertIn("confidence", inv["presets"])
        self.assertIn("moderator", inv["role_links"])
        self.assertIn("/join/", inv["url"])
        self.assertIn("<svg", inv["qr_svg"])

        # 3. Role invite code admits remote IP directly as Moderator (and rejects bogus code)
        mod_code = self.server.state.get_role_invite_codes()["moderator"]
        self.assertTrue(
            self.server.state.authorize(self.token, "198.51.100.77", role_invite_code=mod_code)
        )
        self.assertEqual(self.server.state.get_client_role("198.51.100.77"), "moderator")
        st_bad, _, _ = self._request("GET", f"/{self.token}/join/not-a-valid-code")
        self.assertEqual(st_bad, 403)

        # 4. LAN ping + telemetry
        st, _, raw = self._request("GET", f"/{self.token}/api/ping?bytes=256")
        self.assertEqual(st, 200)
        self.assertEqual(len(json.loads(raw)["pad"]), 256)
        st, _, raw = self._request(
            "POST",
            f"/{self.token}/api/telemetry",
            body=json.dumps({"rtt_ms": 12.5, "transport": "sse", "fallback": True}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["telemetry"]["ws_fallbacks"], 1)

        # 5. Reactions + Stage Handoff HTTP flow (both opt-in by default)
        self.server.state.set_reactions_enabled(True)
        self.server.state.set_stage_handoff_enabled(True)
        st, _, raw = self._request(
            "POST",
            f"/{self.token}/api/reactions",
            body=json.dumps({"kind": "thumbs_up"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["counts"]["thumbs_up"], 1)

        # Host loopback cannot participate in stage handoff directly,
        # while remote co-presenters can request control and host Admin can pass control between them.
        st, _, raw = self._request(
            "POST",
            f"/{self.token}/api/handoff/request",
            body=json.dumps({"note": "Host self"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 400)
        self.assertIn("Host", json.loads(raw)["error"])

        self.server.state.authorize(self.token, "198.51.100.1")
        snap_q = self.server.state.request_stage_control("198.51.100.1", note="Next demo")
        self.assertEqual(len(snap_q["queue"]), 1)
        st, _, raw = self._request(
            "POST",
            f"/{self.token}/api/handoff/pass",
            body=json.dumps({"ip": "198.51.100.1"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["active_ip"], "198.51.100.1")

        # 6. Timed mute + role change via Admin API (first remote IP claims admin; second is manageable)
        self.server.state.authorize(self.token, "198.51.100.88")
        st, _, raw = self._request(
            "POST",
            f"/{self.token}/api/admin/clients/role",
            body=json.dumps({"ip": "198.51.100.88", "role": "moderator"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["role"], "moderator")
        st, _, _ = self._request(
            "POST",
            f"/{self.token}/api/admin/clients/mute",
            body=json.dumps({"ip": "198.51.100.88", "muted": True, "duration_s": 120}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)


if __name__ == "__main__":
    unittest.main()
