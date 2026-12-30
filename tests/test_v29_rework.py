"""Regression & integration tests for Slider v2.9 upgrades."""

from __future__ import annotations

import io
import os
import time
import unittest
from unittest import mock

from slider.backends.mock import MockBackend
from slider.config import build_config
from slider.events import EventBus
from slider.presence import PresenceHub
from slider.presentation import PresentationState
from slider.preview import (
    PreviewCache,
    classify_preview_tier,
    normalize_preview_tier,
)
from slider.state import ServerState
from slider.window_info import WindowInfo


def _make_jpeg_bytes(width: int = 1600, height: int = 900) -> bytes:
    try:
        from PIL import Image
    except ImportError:
        return b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), (34, 88, 170))
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class AdaptivePreviewAndSyncTests(unittest.TestCase):
    """Per-client preview tiers + fast Next/Prev slide bounce-back elimination."""

    def test_classify_preview_tier_adapts_to_viewport_and_zoom(self) -> None:
        self.assertEqual(normalize_preview_tier("HIGH"), "high")
        self.assertEqual(normalize_preview_tier("bogus"), "med")
        # Small unzoomed phone -> low
        self.assertEqual(classify_preview_tier(width=360, height=640, dpr=1.0, zoom=1.0), "low")
        # Standard tablet / laptop -> med
        self.assertEqual(classify_preview_tier(width=1024, height=768, dpr=1.0, zoom=1.0), "med")
        # Large desktop / HiDPI -> high
        self.assertEqual(classify_preview_tier(width=1920, height=1080, dpr=1.0, zoom=1.0), "high")
        # Small phone zoomed into Paint or Remote Inspect (> 1.35x) -> high!
        self.assertEqual(classify_preview_tier(width=360, height=640, dpr=1.0, zoom=1.8), "high")

    def test_preview_cache_capture_once_tier_variants_and_urgent_invalidate(self) -> None:
        master_jpg = _make_jpeg_bytes(1600, 900)
        calls = 0

        def fake_cap(_win: WindowInfo) -> tuple[bytes, str]:
            nonlocal calls
            calls += 1
            return master_jpg, "image/jpeg"

        cache = PreviewCache(enabled=True, min_interval_seconds=60.0, capturer=fake_cap)
        win = WindowInfo(title="Deck.pptx - PowerPoint", icon_key="powerpoint")
        f_low, not_mod_l, etag_l = cache.get_preview_with_etag(win, tier="low")
        f_high, not_mod_h, etag_h = cache.get_preview_with_etag(win, tier="high")
        assert f_low is not None and f_high is not None
        self.assertFalse(not_mod_l)
        self.assertFalse(not_mod_h)
        # Single host capture serves both low and high tier variants!
        self.assertEqual(calls, 1)
        self.assertIn("-low", etag_l)
        self.assertIn("-high", etag_h)
        self.assertNotEqual(etag_l, etag_h)
        # Matching tier ETag returns 304
        _, hit_304, _ = cache.get_preview_with_etag(win, tier="low", if_none_match=etag_l)
        self.assertTrue(hit_304)
        # Urgent invalidation bypasses min_interval_seconds so fresh slides never serve stale bytes
        cache.invalidate(urgent=True)
        f_fresh, _, _ = cache.get_preview_with_etag(win, tier="med")
        self.assertIsNotNone(f_fresh)
        self.assertEqual(calls, 2)

    def test_presence_hub_tracks_per_tier_ws_clients_and_pressure(self) -> None:
        hub = PresenceHub(on_notify=lambda: None, on_client_offline=lambda _ip: None)
        sent_low: list[bytes] = []
        sent_high: list[bytes] = []
        sock_low = mock.MagicMock()
        sock_high = mock.MagicMock()

        hub.register_ws(sock_low, "10.0.0.10", enqueue_preview=lambda p: (sent_low.append(p), True)[1])
        hub.register_ws(sock_high, "10.0.0.20", enqueue_preview=lambda p: (sent_high.append(p), True)[1])
        self.assertTrue(hub.set_ws_preview_tier(sock_low, "low"))
        self.assertTrue(hub.set_ws_preview_tier(sock_high, "high"))
        self.assertEqual(hub.active_ws_tiers(), ["high", "low"])

        from slider.preview import PreviewFrame

        frame = PreviewFrame(
            data=b"abc", content_type="image/jpeg", captured_at=time.monotonic(), version=2
        )
        self.assertEqual(hub.broadcast_ws_preview(frame, delta_packet=b"LOWPKT", tier="low"), 1)
        self.assertEqual(hub.broadcast_ws_preview(frame, delta_packet=b"HIPKT", tier="high"), 1)
        self.assertEqual(sent_low, [b"LOWPKT"])
        self.assertEqual(sent_high, [b"HIPKT"])

    def test_rapid_next_prev_burst_never_bounces_back_to_intermediate_slide(self) -> None:
        pres = PresentationState(total_slides=20, current_slide=1, auto_discover=False)
        gen0 = pres.advance_gen
        # Rapid double-click: 1 -> 2 -> 3
        self.assertEqual(pres.apply_action("next"), 2)
        self.assertEqual(pres.apply_action("next"), 3)
        self.assertGreater(pres.advance_gen, gen0)

        # Observing Slide 1 (origin before click #1) during grace MUST NOT roll back from 3 to 1!
        win_stale_1 = WindowInfo(
            title="Talk.pptx - Slide 1 of 20",
            icon_key="powerpoint",
            parsed_slide=1,
            parsed_total=20,
        )
        pres.sync_from_window(win_stale_1)
        self.assertEqual(pres.current_slide, 3)

        # Observing Slide 2 (intermediate origin) during grace MUST NOT roll back either!
        win_stale_2 = WindowInfo(
            title="Talk.pptx - Slide 2 of 20",
            icon_key="powerpoint",
            parsed_slide=2,
            parsed_total=20,
        )
        pres.sync_from_window(win_stale_2)
        self.assertEqual(pres.current_slide, 3)

        # Observing Slide 3 confirms target cleanly and clears pending grace.
        win_ok_3 = WindowInfo(
            title="Talk.pptx - Slide 3 of 20",
            icon_key="powerpoint",
            parsed_slide=3,
            parsed_total=20,
        )
        pres.sync_from_window(win_ok_3)
        self.assertEqual(pres.current_slide, 3)
        self.assertFalse(pres.is_in_advance_grace())

    def test_stale_generation_observation_rejected_after_jump_and_eventbus_seq_authoritative(
        self,
    ) -> None:
        pres = PresentationState(total_slides=10, current_slide=1, auto_discover=False)
        backend = MockBackend()
        old_gen = pres.advance_gen
        started_before = time.monotonic()
        pres.jump_to_slide(7, backend)
        self.assertEqual(pres.current_slide, 7)
        self.assertTrue(pres.is_in_advance_grace())
        # Observation started before jump or from old_gen is discarded immediately
        with pres._lock:
            applied = pres._reconcile_observed_slide_locked(
                1, observed_started_at=started_before - 0.5, observed_at_gen=old_gen
            )
        self.assertFalse(applied)
        self.assertEqual(pres.current_slide, 7)

        # EventBus stamps authoritative monotonic seq/state_version under lock
        bus = EventBus()
        m1 = bus.publish("state", {"seq": 999, "state_version": 999})
        m2 = bus.publish("state", {"seq": 999, "state_version": 999})
        self.assertEqual(m1.data["seq"], m1.version)
        self.assertEqual(m2.data["seq"], m2.version)
        self.assertEqual(m2.version, m1.version + 1)

    def test_state_get_presentation_snapshot_skips_stale_window_sync_during_grace(self) -> None:
        cfg = build_config(mode="presentation", backend="mock", lock_ip=True)
        state = ServerState(cfg, MockBackend(), preview_cache=PreviewCache(enabled=False))
        try:
            assert state.presentation is not None
            state.presentation.total_slides = 10
            state.presentation.apply_action("next")
            state.presentation.apply_action("next")
            self.assertEqual(state.presentation.current_slide, 3)

            stale_win = WindowInfo(
                title="Deck.pptx - Slide 1 of 10",
                icon_key="powerpoint",
                parsed_slide=1,
                parsed_total=10,
            )
            with mock.patch.object(state, "get_presentation_window", return_value=stale_win):
                snap = state.get_presentation_snapshot()
            self.assertEqual(snap["current_slide"], 3)
        finally:
            state.close()


class QtGuiV29ReworkTests(unittest.TestCase):
    """Offscreen Qt 6 verification for v2.9 Settings width, Single-Client gating, Stage & Live Q&A."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6 import QtWidgets
        except ImportError as exc:
            raise unittest.SkipTest(f"PySide6 unavailable: {exc}") from exc
        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def _make_server_and_backend(self) -> tuple[object, ServerState, object]:
        from slider.qt_gui.bridge import InProcessBackend
        from slider.server import create_server

        cfg = build_config(mode="presentation", backend="mock", lock_ip=True)
        cfg.port = 0
        cfg.enable_preview = False
        srv = create_server(cfg, MockBackend())
        backend = InProcessBackend(srv, remote_url="http://127.0.0.1:41458/tok/")
        return srv, srv.state, backend

    def test_settings_cards_keep_stable_width_when_search_filters(self) -> None:
        from slider.qt_gui.animations import MotionConfig
        from slider.qt_gui.page_config import ConfigStudioPage
        from slider.qt_gui.theme import get_theme

        srv, state, backend = self._make_server_and_backend()
        try:
            page = ConfigStudioPage(
                lambda: backend,  # type: ignore[arg-type]
                get_theme("dark"),
                lambda _m, _t: None,
                lambda: None,
                motion=MotionConfig(reduce_motion=True),
            )
            page.resize(1024, 720)
            page.show()
            self._app.processEvents()
            w_unfiltered = page._sections["appearance"].width()
            page.settings_search_edit.setText("App")
            self._app.processEvents()
            w_filtered = page._sections["appearance"].width()
            self.assertEqual(w_unfiltered, w_filtered)
            self.assertGreater(w_filtered, 400)
            page.close()
        finally:
            srv.server_close()  # type: ignore[attr-defined]
            state.close()

    def test_single_client_hides_qa_and_reactions_on_home_and_settings(self) -> None:
        from slider.qt_gui.animations import MotionConfig
        from slider.qt_gui.page_config import ConfigStudioPage
        from slider.qt_gui.page_session import SessionHomePage
        from slider.qt_gui.theme import get_theme

        class _SyncRunner:
            def submit(self, fn, on_done=None, on_error=None):  # type: ignore[no-untyped-def]
                try:
                    res = fn()
                    if on_done:
                        on_done(res)
                except Exception as exc:
                    if on_error:
                        on_error(str(exc))

        srv, state, backend = self._make_server_and_backend()
        try:
            tk = get_theme("dark")
            motion = MotionConfig(reduce_motion=True)
            home = SessionHomePage(
                lambda: backend,  # type: ignore[arg-type]
                motion,
                tk,
                _SyncRunner(),
                lambda _m, _t: None,
                lambda: None,
                lambda: None,
                lambda: None,
                ui_profile="advanced",
            )
            home.show()
            self._app.processEvents()
            # Single-Client mode (default lock_ip=True) hides Live Q&A, Client Drawing, and Reactions
            home.refresh({"mode": "presentation", "lock_ip": True}, {"remote": "http://127.0.0.1/t/"})
            self._app.processEvents()
            self.assertFalse(home._qa_cell.isVisible())
            self.assertFalse(home._paint_cell.isVisible())
            self.assertFalse(home._reactions_cell.isVisible())

            # Multi-Client mode reveals them cleanly
            home.refresh({"mode": "presentation", "lock_ip": False}, {"remote": "http://127.0.0.1/t/"})
            self._app.processEvents()
            self.assertTrue(home._qa_cell.isVisible())
            self.assertTrue(home._paint_cell.isVisible())
            self.assertTrue(home._reactions_cell.isVisible())
            home.close()

            cfg_page = ConfigStudioPage(
                lambda: backend,  # type: ignore[arg-type]
                tk,
                lambda _m, _t: None,
                lambda: None,
                motion=motion,
            )
            cfg_page.show()
            self._app.processEvents()
            self.assertFalse(cfg_page._qa_row.isVisible())
            cfg_page.room_mode_seg.set_current("multi", emit=True)
            self._app.processEvents()
            self.assertTrue(cfg_page._qa_row.isVisible())
            cfg_page.close()
        finally:
            srv.server_close()  # type: ignore[attr-defined]
            state.close()

    def test_win_close_hover_spec_and_compact_icon_press_scale(self) -> None:
        from PySide6 import QtWidgets

        from slider.qt_gui.animations import MotionConfig, SmoothHoverFilter, _hover_tint_for_widget
        from slider.qt_gui.theme import get_theme

        tk = get_theme("dark")
        close_btn = QtWidgets.QPushButton("")
        close_btn.setObjectName("WinCloseBtn")
        close_btn.setFixedSize(32, 26)
        spec = _hover_tint_for_widget(close_btn, tk)
        assert spec is not None
        fill, border, radius = spec
        self.assertGreater(fill.red(), 180)
        self.assertEqual(radius, 6.0)
        self.assertGreater(border.red(), 180)

        # Compact icon-only header button scales to 0.86 (crisp visible shrink vs 0.95 for labeled buttons)
        icon_btn = QtWidgets.QPushButton("")
        icon_btn.setObjectName("GhostBtn")
        icon_btn.setFixedSize(38, 38)
        filt = SmoothHoverFilter(MotionConfig(reduce_motion=False), tk)
        filt._apply_press_scale(id(icon_btn), icon_btn, 1.0)
        eff = filt._press_effects.get(id(icon_btn))
        assert eff is not None
        self.assertAlmostEqual(eff.scale_factor(), 0.86, places=2)

    def test_stage_preview_size_locked_when_drawings_exist_and_qa_card_layout(self) -> None:
        from slider.qt_gui.animations import MotionConfig
        from slider.qt_gui.page_reports import QaQuestionCard
        from slider.qt_gui.page_room import RoomToolsPage
        from slider.qt_gui.theme import get_theme

        class _SyncRunner:
            def submit(self, fn, on_done=None, on_error=None):  # type: ignore[no-untyped-def]
                try:
                    res = fn()
                    if on_done:
                        on_done(res)
                except Exception as exc:
                    if on_error:
                        on_error(str(exc))

        srv, state, backend = self._make_server_and_backend()
        try:
            tk = get_theme("dark")
            motion = MotionConfig(reduce_motion=True)
            stage = RoomToolsPage(
                lambda: backend,  # type: ignore[arg-type]
                motion,
                tk,
                _SyncRunner(),
                lambda _m, _t: None,
                lambda: None,
            )
            stage.resize(1040, 680)
            stage.show()
            self._app.processEvents()
            stage.refresh({"presentation": {"current_slide": 1, "total_slides": 5}, "clients": []})
            self._app.processEvents()
            h_without_drawings = stage.preview_canvas.height()

            # Add live drawings and open the in-player moderation drawer: preview height MUST NOT shrink!
            state.annotations.begin_stroke(
                slide_key="0:1",
                tool="pen",
                color="#ef4444",
                width=0.006,
                points=[[0.1, 0.1], [0.5, 0.5]],
                client_id="10.0.0.5",
                client_name="Dove",
            )
            stage.refresh(
                {"presentation": {"current_slide": 1, "total_slides": 5}, "clients": []},
            )
            stage._set_draw_mod_drawer_open(True)
            self._app.processEvents()
            h_with_drawings = stage.preview_canvas.height()
            self.assertEqual(h_without_drawings, h_with_drawings)
            self.assertTrue(stage.draw_mod_card.isVisible())
            self.assertIs(stage.draw_mod_card.parentWidget(), stage.preview_canvas)
            stage.close()

            # Reworked YouTube-style Q&A card: borderless upvote pill + header Pin
            card = QaQuestionCard(
                {
                    "id": "q1",
                    "author": "Sloth",
                    "slide_num": 2,
                    "text": "How does adaptive preview quality handle phone zoom?",
                    "status": "approved",
                    "upvotes": 4,
                    "pinned": True,
                },
                tk,
                motion,
            )
            self.assertEqual(card._author_lbl.text(), "Sloth")
            self.assertEqual(card._vote_lbl.text(), "4")
            self.assertEqual(card._btn_pin.text(), "Unpin")
            self.assertIn("border: none", card._vote_box.styleSheet())
        finally:
            srv.server_close()  # type: ignore[attr-defined]
            state.close()


if __name__ == "__main__":
    unittest.main()
