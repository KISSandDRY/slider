"""Tests for per-slide annotations, visual laser pointer, and Linux/Win32 screen overlays."""

from __future__ import annotations

import ctypes
import io
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _server_helpers import ServerTestBase, wait_until
from slider.annotations import (
    MAX_POINTS_PER_STROKE,
    MAX_STROKES_PER_SLIDE,
    AnnotationState,
    clamp_coord,
    make_slide_key,
    normalize_color,
    normalize_width,
)
from slider.overlay import ScreenOverlayController, detect_overlay_capability
from slider.overlay_linux import LinuxOverlayProcess, _draw_overlay_cairo, parse_hex_rgba
from slider.overlay_win32 import (
    bind_win32_overlay_apis,
    hex_to_argb,
    render_overlay_to_graphics,
)


class AnnotationStateTests(unittest.TestCase):
    def test_validation_clamping_and_per_slide_isolation(self) -> None:
        self.assertEqual(clamp_coord(-0.5), 0.0)
        self.assertEqual(clamp_coord(1.8), 1.0)
        with self.assertRaises(ValueError):
            clamp_coord(float("nan"))
        with self.assertRaises(ValueError):
            clamp_coord(True)

        self.assertEqual(normalize_color("#AABBCC"), "#aabbcc")
        self.assertEqual(normalize_color("javascript:alert(1)"), "#ef4444")
        self.assertGreater(normalize_width(9.0, "highlighter"), normalize_width(9.0, "pen"))

        now = {"t": 100.0}
        state = AnnotationState(clock=lambda: now["t"])
        state.set_active_slide(make_slide_key(1, 1))
        st1 = state.begin_stroke(
            stroke_id="a1",
            tool="pen",
            color="#38bdf8",
            width=0.006,
            points=[[0.1, 0.2]],
        )
        self.assertTrue(state.append_points(stroke_id=st1["id"], points=[[0.3, 0.4], [1.5, -0.2]]))
        self.assertEqual(state.snapshot()["strokes"][0]["points"][-1], [1.0, 0.0])

        # Switch to slide 2 -> slide 1 strokes stay preserved separately
        self.assertTrue(state.set_active_slide(make_slide_key(1, 2)))
        self.assertEqual(state.snapshot()["strokes"], [])
        state.begin_stroke(stroke_id="b1", tool="highlighter", color="#facc15", points=[[0.5, 0.5]])
        self.assertEqual(len(state.snapshot()["strokes"]), 1)

        # Back to slide 1 -> original ink restored
        state.set_active_slide(make_slide_key(1, 1))
        self.assertEqual([s["id"] for s in state.snapshot()["strokes"]], ["a1"])

        # Undo, clear_slide, and clear_all
        self.assertTrue(state.undo())
        self.assertFalse(state.undo())
        state.set_active_slide(make_slide_key(1, 2))
        self.assertEqual(len(state.snapshot()["strokes"]), 1)
        self.assertTrue(state.clear_slide())
        self.assertFalse(state.clear_slide())

        # Laser auto-expires after idle timeout
        state.set_laser(active=True, x=0.25, y=0.75, color="#ef4444")
        self.assertTrue(state.snapshot()["laser"]["active"])
        now["t"] += 2.0
        self.assertFalse(state.snapshot()["laser"]["active"])

        # Clear all resets ink across slides and laser
        state.begin_stroke(slide_key="1:1", points=[[0.2, 0.2]])
        state.begin_stroke(slide_key="1:3", points=[[0.4, 0.4]])
        state.set_laser(active=True, x=0.5, y=0.5)
        self.assertTrue(state.clear_all())
        self.assertEqual(state.snapshot("1:1")["strokes"], [])
        self.assertEqual(state.snapshot("1:3")["strokes"], [])
        self.assertFalse(state.snapshot()["laser"]["active"])

    def test_stroke_and_point_caps_are_enforced(self) -> None:
        state = AnnotationState()
        for i in range(MAX_STROKES_PER_SLIDE + 15):
            state.begin_stroke(stroke_id=f"s{i}", points=[[0.1, 0.1]])
        self.assertEqual(len(state.snapshot()["strokes"]), MAX_STROKES_PER_SLIDE)

        state.clear_all()
        state.begin_stroke(stroke_id="big", points=[[0.1, 0.1]])
        for _ in range(10):
            state.append_points(stroke_id="big", points=[[0.2, 0.2]] * 100)
        self.assertLessEqual(len(state.snapshot()["strokes"][0]["points"]), MAX_POINTS_PER_STROKE)


class CrossPlatformOverlayTests(unittest.TestCase):
    def test_linux_cairo_draw_and_hex_conversion(self) -> None:
        r, g, b, a = parse_hex_rgba("#38bdf8", 0.36)
        self.assertAlmostEqual(r, 0x38 / 255.0, places=3)
        self.assertAlmostEqual(g, 0xBD / 255.0, places=3)
        self.assertAlmostEqual(b, 0xF8 / 255.0, places=3)
        self.assertAlmostEqual(a, 0.36, places=3)

        ctx = MagicMock()
        fake_cairo = MagicMock()
        _draw_overlay_cairo(
            ctx,
            fake_cairo,
            1920,
            1080,
            strokes=[
                {"tool": "pen", "color": "#ef4444", "width": 0.005, "points": [[0.1, 0.2], [0.4, 0.5]]},
                {"tool": "highlighter", "color": "#facc15", "width": 0.03, "points": [[0.2, 0.2]]},
            ],
            laser={"active": True, "x": 0.5, "y": 0.5, "color": "#ef4444"},
        )
        ctx.stroke.assert_called_once()
        # Single-point highlighter dot + radial laser dot -> 2 fill calls
        self.assertEqual(ctx.fill.call_count, 2)
        fake_cairo.RadialGradient.assert_called_once()

    def test_linux_overlay_process_lifecycle_with_mock_subprocess(self) -> None:
        written_chunks: list[str] = []

        class _FakeStdin:
            def write(self, data: str) -> int:
                written_chunks.append(data)
                return len(data)

            def flush(self) -> None:
                pass

            def close(self) -> None:
                pass

        fake_proc = MagicMock()
        fake_proc.stdin = _FakeStdin()
        fake_proc.stdout = io.StringIO("ready:wayland\n")
        fake_proc.stderr = io.StringIO("")
        fake_proc.poll.return_value = None
        fake_proc.wait.return_value = 0

        with (
            patch("slider.overlay_linux.subprocess.Popen", return_value=fake_proc),
            patch("slider.overlay_linux.select.select", return_value=([fake_proc.stdout], [], [])),
        ):
            proc = LinuxOverlayProcess(python_bin="/usr/bin/python3")
            proc.start()
            self.assertEqual(proc.backend_mode, "wayland")
            proc.push_state({"strokes": [], "laser": {"active": True, "x": 0.5, "y": 0.5}})
            proc.stop()
        lines = [json.loads(line) for line in "".join(written_chunks).splitlines() if line.strip()]
        self.assertEqual(lines[0]["cmd"], "state")
        self.assertEqual(lines[-1]["cmd"], "quit")

    def test_win32_overlay_64bit_bindings_and_gdiplus_render(self) -> None:
        self.assertEqual(hex_to_argb("#38bdf8", 0x80), 0x8038BDF8)
        self.assertEqual(hex_to_argb("invalid", 255), 0xFFEF4444)

        user32, gdi32, gdiplus, kernel32 = MagicMock(), MagicMock(), MagicMock(), MagicMock()
        bind_win32_overlay_apis(user32, gdi32, gdiplus, kernel32)
        # Critical 64-bit Win32 handle restype checks (prevent pointer truncation)
        self.assertIs(kernel32.GetModuleHandleW.restype, ctypes.c_void_p)
        self.assertIs(user32.CreateWindowExW.restype, ctypes.c_void_p)
        self.assertIs(user32.GetDC.restype, ctypes.c_void_p)
        self.assertIs(gdi32.CreateCompatibleDC.restype, ctypes.c_void_p)
        self.assertIs(gdi32.CreateDIBSection.restype, ctypes.c_void_p)
        self.assertIs(gdi32.SelectObject.restype, ctypes.c_void_p)

        # Simulate GDI+ pen & brush creation returning non-null pointers
        def fake_create_pen(_argb: int, _w: float, _unit: int, out_ptr: object) -> int:
            out_ptr._obj.value = 0x1001  # type: ignore[attr-defined]
            return 0

        def fake_create_brush(_argb: int, out_ptr: object) -> int:
            out_ptr._obj.value = 0x2002  # type: ignore[attr-defined]
            return 0

        gdiplus.GdipCreatePen1.side_effect = fake_create_pen
        gdiplus.GdipCreateSolidFill.side_effect = fake_create_brush
        render_overlay_to_graphics(
            gdiplus,
            ctypes.c_void_p(0x9999),
            1920,
            1080,
            strokes=[
                {
                    "tool": "highlighter",
                    "color": "#facc15",
                    "width": 0.03,
                    "points": [[0.2, 0.3], [0.7, 0.3]],
                },
                {"tool": "pen", "color": "#ef4444", "width": 0.006, "points": [[0.5, 0.5]]},
            ],
            laser={"active": True, "x": 0.6, "y": 0.4, "color": "#ef4444"},
        )
        gdiplus.GdipGraphicsClear.assert_called_once()
        gdiplus.GdipDrawLines.assert_called_once()
        # 1 single-point pen dot + 4 concentric laser rings = 5 ellipses
        self.assertEqual(gdiplus.GdipFillEllipse.call_count, 5)
        gdiplus.GdipDeletePen.assert_called_once()
        self.assertEqual(gdiplus.GdipDeleteBrush.call_count, 5)

    def test_overlay_controller_lazy_start_and_capabilities(self) -> None:
        with patch("slider.overlay.sys.platform", "win32"):
            cap = detect_overlay_capability()
            self.assertEqual(cap.backend, "win32_layered")
            self.assertTrue(cap.ready)
        with patch("slider.overlay.sys.platform", "darwin"):
            cap = detect_overlay_capability()
            self.assertFalse(cap.ready)

        started = threading.Event()
        pushed: list[dict[str, object]] = []
        stopped = threading.Event()

        class _FakeOverlay:
            backend_mode = "test_overlay"

            def start(self) -> None:
                started.set()

            def push_state(self, snapshot: dict[str, object]) -> None:
                pushed.append(snapshot)

            def stop(self) -> None:
                stopped.set()

        ctrl = ScreenOverlayController(
            enabled=True,
            backend_factory=lambda: (_FakeOverlay(), "test_overlay"),
        )
        try:
            # Empty snapshot must NOT spawn the overlay process/window
            ctrl.push_snapshot({"strokes": [], "laser": {"active": False}})
            self.assertFalse(started.is_set())

            # First stroke triggers lazy startup and pushes frame
            ctrl.push_snapshot(
                {"strokes": [{"id": "s1", "points": [[0.1, 0.1]]}], "laser": {"active": False}}
            )
            self.assertTrue(started.wait(timeout=1.5))
            self.assertTrue(wait_until(lambda: len(pushed) >= 1, timeout=1.5))
            self.assertTrue(ctrl.status_dict()["active"])
        finally:
            ctrl.stop()
        self.assertTrue(stopped.is_set())


class AnnotationHttpIntegrationTests(ServerTestBase):
    def test_http_annotations_crud_and_mute_enforcement(self) -> None:
        self.server.state.overlay = ScreenOverlayController(enabled=False)
        status, _, raw = self._request("GET", f"/{self.token}/api/annotations")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["strokes"], [])

        body = json.dumps(
            {
                "op": "begin",
                "id": "stroke1",
                "tool": "highlighter",
                "color": "#facc15",
                "points": [[0.2, 0.2], [0.8, 0.2]],
            }
        ).encode("utf-8")
        status, _, raw = self._request(
            "POST",
            f"/{self.token}/api/annotate",
            body=body,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(raw)["strokes"]), 1)

        # Mute client -> annotate POST rejected with HTTP 423
        with self.server.state._ip_lock:
            self.server.state._muted_ips.add("127.0.0.1")
        status, _, _ = self._request(
            "POST",
            f"/{self.token}/api/annotate",
            body=json.dumps({"op": "clear_all"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 423)

        # Unmute and clear
        with self.server.state._ip_lock:
            self.server.state._muted_ips.discard("127.0.0.1")
        status, _, raw = self._request(
            "POST",
            f"/{self.token}/api/annotate",
            body=json.dumps({"op": "clear_all"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["strokes"], [])

    def test_active_drawers_pressure_overlays_and_idle_telemetry(self) -> None:
        from unittest.mock import MagicMock

        from slider.annotations import AnnotationState
        from slider.overlay_linux import _draw_overlay_cairo
        from slider.overlay_win32 import render_overlay_to_graphics
        from slider.telemetry import TelemetryTracker

        clock_t = [100.0]
        ann = AnnotationState(clock=lambda: clock_t[0])
        ann.begin_stroke(
            stroke_id="p1",
            tool="pen",
            color="#38bdf8",
            width=0.008,
            points=[[0.1, 0.2, 0.4], [0.4, 0.5, 1.5]],
            client_id="10.0.0.7",
            client_name="Otter",
        )
        snap = ann.snapshot()
        self.assertEqual(len(snap["active_drawers"]), 1)
        self.assertEqual(snap["active_drawers"][0]["client_name"], "Otter")
        self.assertAlmostEqual(snap["active_drawers"][0]["x"], 0.4)

        # Cairo overlay renders per-segment pressure widths and Miro author pill
        cairo_ctx = MagicMock()
        cairo_ctx.text_extents.return_value = MagicMock(x_advance=42.0)
        fake_cairo = MagicMock()
        _draw_overlay_cairo(
            cairo_ctx,
            fake_cairo,
            1280,
            720,
            snap["strokes"],
            {"active": False},
            snap["active_drawers"],
        )
        line_widths = [call.args[0] for call in cairo_ctx.set_line_width.call_args_list]
        self.assertTrue(any(w > 4.0 for w in line_widths))
        cairo_ctx.show_text.assert_called_with("Otter")

        # Win32 GDI+ overlay renders variable-pressure segment pen + author badge
        gdip = MagicMock()
        gdip.GdipCreatePen1.side_effect = lambda _argb, _w, _u, out: setattr(out._obj, "value", 1) or 0
        gdip.GdipCreateSolidFill.side_effect = lambda _argb, out: setattr(out._obj, "value", 2) or 0
        render_overlay_to_graphics(
            gdip, 99, 1280, 720, snap["strokes"], {"active": False}, snap["active_drawers"]
        )
        self.assertGreaterEqual(gdip.GdipDrawLines.call_count, 1)
        self.assertGreaterEqual(gdip.GdipFillEllipse.call_count, 1)

        # Active drawers expire after TTL
        clock_t[0] += 3.0
        self.assertEqual(ann.snapshot()["active_drawers"], [])

        # Idle telemetry does not repeat stale RTT across history buckets
        tel = TelemetryTracker()
        tel.record_rtt(12.0, client_ip="10.0.0.7")
        tel._last_rtt_mono -= 30.0
        tel._last_history_mono = 0.0
        s = tel.snapshot()
        self.assertIsNone(s["history"][-1]["rtt_ms"])


if __name__ == "__main__":
    unittest.main()
