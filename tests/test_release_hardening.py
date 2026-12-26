"""Tests for release hardening, smart GUI/CLI launch, schema guards, retention/ephemeral mode, slide diff, Return-to-deck, update checks, and SBOM."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import build_exe
import generate_sbom

from _server_helpers import ServerTestBase
from slider.cli import main as cli_main
from slider.config import ConfigError, build_config
from slider.deck_parsers import compute_slide_diff, load_deck
from slider.errors import (
    RECOVERY_STEPS,
    SchemaVersionError,
    format_recovery_guide_text,
    format_user_error,
)
from slider.launch_mode import detect_launch_mode
from slider.preview import (
    PreviewFrame,
    RemoteTileStreamEncoder,
    decode_psf2_packet,
    encode_psf2_packet,
)
from slider.reports import (
    REPORT_SCHEMA_VERSION,
    build_session_report,
    validate_report_schema,
)
from slider.retention import RetentionManager, RetentionPolicy, purge_all_local_traces
from slider.session_file import (
    SESSION_SCHEMA_VERSION,
    LocalSessionInfo,
    read_session_file,
    write_session_file,
)
from slider.trust_store import TrustStore
from slider.updates import (
    check_github_releases,
    is_newer_version,
    load_update_check_pref,
    parse_semver,
    save_update_check_pref,
)


def _make_minimal_pptx(path: Path, slides: list[tuple[str, str]]) -> Path:
    """Write a minimal valid .pptx archive with slide titles and optional speaker notes."""
    with zipfile.ZipFile(path, "w") as zf:
        for idx, (title, notes) in enumerate(slides, start=1):
            slide_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                f"<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{title}</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld>"
                "</p:sld>"
            )
            zf.writestr(f"ppt/slides/slide{idx}.xml", slide_xml)
            if notes:
                rels_xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    f'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide{idx}.xml"/>'
                    "</Relationships>"
                )
                notes_xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                    f"<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{notes}</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld>"
                    "</p:notes>"
                )
                zf.writestr(f"ppt/slides/_rels/slide{idx}.xml.rels", rels_xml)
                zf.writestr(f"ppt/notesSlides/notesSlide{idx}.xml", notes_xml)
    return path


class LaunchModeAndSchemaGuardTests(unittest.TestCase):
    def _ns(self, **kwargs: object) -> SimpleNamespace:
        defaults = {
            "gui": False,
            "no_gui": False,
            "tui": False,
            "plain": False,
            "daemon_child": False,
        }
        defaults.update(kwargs)
        return SimpleNamespace(**defaults)

    def test_smart_launch_mode_terminal_vs_double_clicked_exe(self) -> None:
        # Windows: double-clicked exe has 1 console process (itself) -> GUI
        self.assertEqual(
            detect_launch_mode(
                self._ns(),
                has_display=True,
                has_pyside6=True,
                is_tty=True,
                platform="win32",
                frozen=True,
                win_console_procs=1,
            ),
            "gui",
        )
        # Windows: launched inside cmd.exe/PowerShell (2+ console processes) -> TUI
        self.assertEqual(
            detect_launch_mode(
                self._ns(),
                has_display=True,
                has_pyside6=True,
                is_tty=True,
                platform="win32",
                frozen=True,
                win_console_procs=2,
            ),
            "tui",
        )
        # Windows: double-clicked without PySide6 installed -> fallback CLI
        self.assertEqual(
            detect_launch_mode(
                self._ns(),
                has_display=True,
                has_pyside6=False,
                is_tty=True,
                platform="win32",
                frozen=True,
                win_console_procs=1,
            ),
            "tui",
        )
        # Explicit --gui from terminal -> GUI
        self.assertEqual(
            detect_launch_mode(
                self._ns(gui=True),
                has_display=True,
                has_pyside6=True,
                is_tty=True,
                platform="linux",
            ),
            "gui",
        )
        # Explicit --no-gui overrides double-click auto-GUI
        self.assertEqual(
            detect_launch_mode(
                self._ns(no_gui=True),
                has_display=True,
                has_pyside6=True,
                is_tty=False,
                platform="win32",
                frozen=True,
                win_console_procs=0,
            ),
            "plain",
        )
        # Linux desktop launcher (frozen, no TTY, non-pipe stdout) -> GUI
        with open(os.devnull, "r+b") as devnull:
            self.assertEqual(
                detect_launch_mode(
                    self._ns(),
                    has_display=True,
                    has_pyside6=True,
                    is_tty=False,
                    platform="linux",
                    frozen=True,
                    stdin_stream=devnull,
                    stdout_stream=devnull,
                ),
                "gui",
            )
        # Piped CLI / StringIO test harness stays plain CLI
        self.assertEqual(
            detect_launch_mode(
                self._ns(),
                has_display=True,
                has_pyside6=True,
                is_tty=False,
                platform="linux",
                frozen=False,
                stdin_stream=io.StringIO(),
                stdout_stream=io.StringIO(),
            ),
            "plain",
        )

    def test_schema_migration_guards_session_trust_config_and_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Session file: legacy v1 -> migrates cleanly; future v99 -> clean SchemaVersionError
            sess_path = root / "session.json"
            sess_path.write_text(
                json.dumps(
                    {
                        "pid": 1234,
                        "host": "0.0.0.0",
                        "port": 41458,
                        "connect_host": "127.0.0.1",
                        "token": "tok123",
                        "ctl_secret": "sec123",
                    }
                ),
                encoding="utf-8",
            )
            legacy = read_session_file(path=sess_path)
            self.assertIsNotNone(legacy)
            assert legacy is not None
            self.assertEqual(legacy.schema_version, 1)

            write_session_file(
                LocalSessionInfo(
                    pid=42,
                    host="0.0.0.0",
                    port=41458,
                    connect_host="127.0.0.1",
                    is_tls=False,
                    tls_sha256="",
                    token="tok",
                    ctl_secret="ctl",
                    invite_url="http://127.0.0.1:41458/tok/",
                    mode="presentation",
                    admin_mode="first",
                    started_at=1.0,
                ),
                path=sess_path,
            )
            written = json.loads(sess_path.read_text(encoding="utf-8"))
            self.assertEqual(written["schema_version"], SESSION_SCHEMA_VERSION)

            written["schema_version"] = 99
            sess_path.write_text(json.dumps(written), encoding="utf-8")
            self.assertIsNone(read_session_file(path=sess_path))
            with self.assertRaises(SchemaVersionError):
                read_session_file(path=sess_path, strict_schema=True)

            # Trust store future version opens read-only without corrupting disk file
            trust_path = root / "trusted.json"
            future_trust = {
                "version": 99,
                "devices": [{"mac": "aa:bb:cc:dd:ee:ff", "label": "FuturePhone"}],
            }
            trust_path.write_text(json.dumps(future_trust), encoding="utf-8")
            ts = TrustStore(trust_path)
            self.assertTrue(ts.is_trusted("aa:bb:cc:dd:ee:ff"))
            self.assertIn("read-only", ts.schema_notice.lower())
            ts.trust("11:22:33:44:55:66", label="New")
            disk_after = json.loads(trust_path.read_text(encoding="utf-8"))
            self.assertEqual(disk_after["version"], 99)
            self.assertEqual(len(disk_after["devices"]), 1)

            # Config file newer schema raises clean ConfigError upgrade notice
            cfg_path = root / "future.toml"
            cfg_path.write_text('schema_version = 99\nmode = "presentation"\n', encoding="utf-8")
            with self.assertRaises(ConfigError) as cfg_ctx:
                build_config(config_path=cfg_path)
            self.assertIn("upgrade", str(cfg_ctx.exception).lower())

        # Report schema validation
        rep = build_session_report(qa_snapshot={}, rehearsal_snapshot={})
        self.assertEqual(rep["schema_version"], REPORT_SCHEMA_VERSION)
        norm_ok, notice_ok = validate_report_schema(rep)
        self.assertEqual(notice_ok, "")
        self.assertEqual(norm_ok["schema_version"], REPORT_SCHEMA_VERSION)
        rep.pop("schema_version")
        norm_legacy, notice_legacy = validate_report_schema(rep)
        self.assertIn("legacy", notice_legacy.lower())
        self.assertEqual(norm_legacy["schema_version"], REPORT_SCHEMA_VERSION)
        with self.assertRaises(SchemaVersionError):
            validate_report_schema({"schema_version": 99})

    def test_clean_user_facing_error_boundary_and_recovery_guide(self) -> None:
        guide = format_recovery_guide_text()
        self.assertGreaterEqual(len(RECOVERY_STEPS), 4)
        self.assertIn("slider --doctor", guide)
        self.assertIn("slider debug-bundle", guide)

        msg = format_user_error(RuntimeError("boom"))
        self.assertIn("RuntimeError", msg)
        self.assertIn("slider --doctor", msg)

        stderr_buf = io.StringIO()
        with (
            patch("slider.cli._main_with_parsed_args", side_effect=RuntimeError("unexpected crash")),
            patch("sys.stderr", stderr_buf),
        ):
            rc = cli_main(["--no-gui"])
        self.assertEqual(rc, 1)
        self.assertIn("Slider error:", stderr_buf.getvalue())
        self.assertNotIn("Traceback (most recent call last)", stderr_buf.getvalue())


class RetentionEphemeralAndUpdatesTests(unittest.TestCase):
    def test_retention_manager_and_local_trace_purge(self) -> None:
        stop_ev = threading.Event()
        calls: list[str] = []

        def _purge(reason: str) -> dict[str, int]:
            calls.append(reason)
            return {"qa": 2, "strokes": 3, "logs": 5}

        mgr = RetentionManager(
            policy=RetentionPolicy(retention_minutes=0.0, purge_on_exit=True, ephemeral=False),
            purge_callback=_purge,
            stop_event=stop_ev,
        )
        res = mgr.purge_now(reason="manual")
        self.assertEqual(res["purged"]["qa"], 2)
        self.assertEqual(res["purge_count"], 1)

        updated = mgr.update_policy(retention_minutes=15.0, purge_on_exit=True)
        self.assertEqual(updated["retention_minutes"], 15.0)
        self.assertIsNotNone(updated["next_purge_in_s"])

        end_counts = mgr.on_session_end()
        self.assertIsNotNone(end_counts)
        self.assertIn("session_end", calls)
        stop_ev.set()

        # purge_all_local_traces cleans every Slider artifact on a public machine
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_dir = root / "cache" / "slider" / "decks"
            state_dir = root / "state" / "slider"
            trust_file = root / "cfg" / "slider" / "trusted_devices.json"
            prefs_file = root / "cfg" / "slider" / "preferences.json"
            cache_dir.mkdir(parents=True)
            state_dir.mkdir(parents=True)
            trust_file.parent.mkdir(parents=True)
            (cache_dir / "thumb.jpg").write_bytes(b"jpg")
            (state_dir / "session.json").write_text("{}", encoding="utf-8")
            trust_file.write_text("{}", encoding="utf-8")
            prefs_file.write_text("{}", encoding="utf-8")

            summary = purge_all_local_traces(
                deck_cache_dir=cache_dir,
                state_dir=state_dir,
                trust_store_path=trust_file,
                prefs_path=prefs_file,
            )
            self.assertTrue(summary["ok"])
            self.assertGreaterEqual(summary["removed_count"], 4)
            self.assertFalse(cache_dir.exists())
            self.assertFalse(state_dir.exists())
            self.assertFalse(trust_file.exists())
            self.assertFalse(prefs_file.exists())

    def test_ephemeral_config_disables_trust_store_and_enables_purge_on_exit(self) -> None:
        cfg = build_config(ephemeral=True)
        self.assertTrue(cfg.ephemeral)
        self.assertTrue(cfg.purge_on_exit)
        self.assertFalse(cfg.use_trust_store)

    def test_opt_in_github_update_check_and_prefs(self) -> None:
        self.assertEqual(parse_semver("v1.4.0"), (1, 4, 0, 4, 0))
        self.assertTrue(is_newer_version("1.4.0", "1.3.1"))
        self.assertFalse(is_newer_version("1.3.1", "1.3.1"))
        self.assertFalse(is_newer_version("1.3.1a1", "1.3.1"))

        res_new = check_github_releases(
            current_version="1.3.1",
            fetch_json=lambda _u, _t: {
                "tag_name": "v1.4.0",
                "html_url": "https://github.com/KISSandDRY/slider/releases/tag/v1.4.0",
            },
        )
        self.assertTrue(res_new.update_available)
        self.assertEqual(res_new.latest_version, "1.4.0")
        self.assertIn("github.com", res_new.release_url)

        res_bad_repo = check_github_releases(repo="not a valid repo!!")
        self.assertTrue(res_bad_repo.error)

        with tempfile.TemporaryDirectory() as tmp:
            pref_path = Path(tmp) / "preferences.json"
            # Ephemeral mode never persists prefs
            self.assertFalse(save_update_check_pref(True, ephemeral=True, path=pref_path))
            self.assertFalse(pref_path.exists())
            self.assertFalse(load_update_check_pref(ephemeral=True, path=pref_path))
            # Normal mode persists opt-in toggle cleanly
            self.assertTrue(save_update_check_pref(True, ephemeral=False, path=pref_path))
            self.assertTrue(load_update_check_pref(ephemeral=False, path=pref_path))


class SlideDiffAndPsf2StreamTests(unittest.TestCase):
    def test_compute_slide_diff_flags_changed_and_added_slides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p1 = _make_minimal_pptx(
                Path(tmp) / "v1.pptx",
                [("Intro", "Welcome"), ("Agenda", "Notes A")],
            )
            p2 = _make_minimal_pptx(
                Path(tmp) / "v2.pptx",
                [("Intro", "Welcome"), ("Agenda Updated", "Notes B"), ("Demo", "")],
            )
            d1 = load_deck(p1, render_thumbnails=False, use_disk_cache=False)
            d2 = load_deck(p2, render_thumbnails=False, use_disk_cache=False)
            try:
                diff = compute_slide_diff(d1, d2)
                self.assertEqual(diff["changed_slides"], [2])
                self.assertEqual(diff["added_slides"], [3])
                self.assertEqual(diff["removed_count"], 0)
            finally:
                d1.close()
                d2.close()

    def test_psf2_dirty_tile_delta_encoding_and_decoding(self) -> None:
        pkt = encode_psf2_packet(7, 320, 180, [(40, 30, 80, 60, b"\xff\xd8jpg\xff\xd9")], keyframe=False)
        decoded = decode_psf2_packet(pkt)
        self.assertIsNotNone(decoded)
        assert decoded is not None
        ver, w, h, kf, rects = decoded
        self.assertEqual((ver, w, h, kf), (7, 320, 180, False))
        self.assertEqual(len(rects), 1)
        self.assertEqual(rects[0][:4], (40, 30, 80, 60))

        try:
            from PIL import Image, ImageDraw
        except ImportError:
            return

        enc = RemoteTileStreamEncoder(cols=8, rows=6)
        img1 = Image.new("RGB", (320, 240), color=(20, 30, 50))
        b1 = io.BytesIO()
        img1.save(b1, format="JPEG", quality=80)
        f1 = PreviewFrame(data=b1.getvalue(), content_type="image/jpeg", captured_at=1.0, version=1)

        res1 = enc.encode_frame(f1)
        self.assertIsNotNone(res1)
        assert res1 is not None
        d1_pkt, kf1_pkt = res1
        self.assertEqual(d1_pkt, kf1_pkt)
        dec1 = decode_psf2_packet(kf1_pkt)
        assert dec1 is not None
        self.assertTrue(dec1[3])

        # Identical frame -> zero bytes sent!
        res_same = enc.encode_frame(
            PreviewFrame(data=b1.getvalue(), content_type="image/jpeg", captured_at=2.0, version=2)
        )
        self.assertEqual(res_same, (None, b""))

        # Small localized change (e.g. cursor moving in top-left corner) -> tiny delta packet!
        img2 = img1.copy()
        draw = ImageDraw.Draw(img2)
        draw.rectangle([4, 4, 24, 24], fill=(240, 240, 240))
        b2 = io.BytesIO()
        img2.save(b2, format="JPEG", quality=80)
        res2 = enc.encode_frame(
            PreviewFrame(data=b2.getvalue(), content_type="image/jpeg", captured_at=3.0, version=3)
        )
        self.assertIsNotNone(res2)
        assert res2 is not None
        delta_pkt, kf2_pkt = res2
        self.assertIsNotNone(delta_pkt)
        assert delta_pkt is not None
        dec2 = decode_psf2_packet(delta_pkt)
        assert dec2 is not None
        self.assertFalse(dec2[3])
        self.assertLess(len(delta_pkt), len(kf2_pkt))


class PackagingAndSbomTests(unittest.TestCase):
    def test_qt6_pyinstaller_plugin_lockdown_and_smoke_test(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plug = Path(tmp) / "plugins"
            (plug / "platforms").mkdir(parents=True)
            (plug / "platforms" / "qwindows.dll").write_bytes(b"dll")
            (plug / "platforms" / "qoffscreen.dll").write_bytes(b"dll")
            (plug / "platforms" / "libqwayland-generic.so").write_bytes(b"so")
            (plug / "platforms" / "libqxcb.so").write_bytes(b"so")
            (plug / "platforms" / "qcocoa.dylib").write_bytes(b"dylib")

            win_args, win_hidden = build_exe.collect_qt6_pyinstaller_args(
                "windows", ";", plugins_dir=plug
            )
            self.assertIn("PySide6.QtWidgets", win_hidden)
            self.assertIn("--exclude-module", win_args)
            self.assertTrue(any("qwindows.dll" in a for a in win_args))

            lin_args, _ = build_exe.collect_qt6_pyinstaller_args("linux", ":", plugins_dir=plug)
            self.assertTrue(any("libqwayland-generic.so" in a for a in lin_args))
            self.assertTrue(any("libqxcb.so" in a for a in lin_args))

            mac_args, _ = build_exe.collect_qt6_pyinstaller_args("macos", ":", plugins_dir=plug)
            self.assertTrue(any("qcocoa.dylib" in a for a in mac_args))

            fake_bin = Path(tmp) / "slider-test"
            fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            def _fake_smoke_run(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
                if "--version" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="slider 1.3.1\n", stderr="")
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps(
                        {"version": "1.3.1", "mdns": {}, "overlay": {}, "tray": {"pyside6": True}}
                    ),
                    stderr="",
                )

            ok, msg = build_exe.smoke_test_binary(
                fake_bin, expected_version="1.3.1", expect_qt=True, run=_fake_smoke_run
            )
            self.assertTrue(ok, msg)

    def test_cyclonedx_sbom_generator(self) -> None:
        sbom = generate_sbom.build_cyclonedx_sbom()
        self.assertEqual(sbom["bomFormat"], "CycloneDX")
        self.assertEqual(sbom["specVersion"], "1.5")
        self.assertEqual(sbom["metadata"]["component"]["name"], "slider")


class ReleaseHardeningHttpIntegrationTests(ServerTestBase):
    def test_admin_retention_and_debug_bundle_endpoints(self) -> None:
        self.server.state.set_qa_enabled(True)
        self.server.state.set_join_pin(enabled=True, pin="654321")
        self.server.state.submit_qa_question("Will this be purged?", client_id="198.51.100.55")
        self.server.state.annotations.begin_stroke(
            slide_key="d0:s1",
            color="#ef4444",
            width=4.0,
            tool="pen",
            points=[[0.1, 0.1], [0.5, 0.5]],
            client_id="127.0.0.1",
        )

        # GET /api/admin/debug-bundle (sanitized ZIP with RECOVERY.txt and scrubbed PIN/token)
        st_zip, zip_hdrs, zip_raw = self._request("GET", f"/{self.token}/api/admin/debug-bundle")
        self.assertEqual(st_zip, 200)
        self.assertEqual(zip_hdrs.get("content-type"), "application/zip")
        with zipfile.ZipFile(io.BytesIO(zip_raw), "r") as zf:
            names = set(zf.namelist())
            self.assertTrue({"doctor.json", "server_state.json", "logs.txt", "RECOVERY.txt"} <= names)
            state_txt = zf.read("server_state.json").decode("utf-8")
            self.assertNotIn("654321", state_txt)
            self.assertNotIn(self.token, state_txt)

        # POST /api/admin/retention & /api/admin/retention/purge
        st_ret, _, ret_body = self._request(
            "POST",
            f"/{self.token}/api/admin/retention",
            body=json.dumps({"retention_minutes": 10, "purge_on_exit": True}).encode("utf-8"),
        )
        self.assertEqual(st_ret, 200)
        self.assertEqual(json.loads(ret_body)["retention"]["retention_minutes"], 10.0)

        st_purge, _, purge_body = self._request(
            "POST", f"/{self.token}/api/admin/retention/purge", body=b"{}"
        )
        self.assertEqual(st_purge, 200)
        purge_data = json.loads(purge_body)
        self.assertEqual(purge_data["purge_result"]["purged"]["qa"], 1)
        self.assertEqual(purge_data["purge_result"]["purged"]["strokes"], 1)
        self.assertEqual(len(self.server.state.qa.snapshot()["items"]), 0)


if __name__ == "__main__":
    unittest.main()
