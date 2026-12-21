"""Tests for slide deck parsing (.pptx/.odp/.pdf) and PresentationState jumps."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from _server_helpers import wait_until

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from slider.backends.mock import MockBackend
from slider.presentation import (
    AppSlideProbe,
    DeckError,
    PresentationDeck,
    PresentationState,
    SlideInfo,
    find_open_deck_for_browser,
    find_open_deck_in_linux_proc,
    load_deck,
    probe_windows_powerpoint,
)
from slider.preview import encode_rgb24_bmp
from slider.window_info import WindowInfo


class PresentationTests(unittest.TestCase):
    def test_load_pptx_extracts_slide_count_and_titles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pptx_path = Path(tmp) / "talk.pptx"
            with zipfile.ZipFile(pptx_path, "w") as zf:
                zf.writestr(
                    "ppt/slides/slide1.xml",
                    '<p:sld xmlns:p="http://p" xmlns:a="http://a"><a:t>Welcome</a:t></p:sld>',
                )
                zf.writestr(
                    "ppt/slides/slide2.xml",
                    '<p:sld xmlns:p="http://p" xmlns:a="http://a"><a:t>Architecture</a:t></p:sld>',
                )

            deck = load_deck(pptx_path, render_thumbnails=False)
            self.assertEqual(deck.total_slides, 2)
            self.assertEqual(deck.slides[0].title, "Welcome")
            self.assertEqual(deck.slides[1].title, "Architecture")

    def test_load_odp_extracts_slide_count_and_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            odp_path = Path(tmp) / "slides.odp"
            xml = (
                '<office:document-content xmlns:office="urn:o" xmlns:draw="urn:d" xmlns:text="urn:t">'
                "<office:body><office:presentation>"
                '<draw:page draw:name="Intro"><text:p>Hello</text:p></draw:page>'
                '<draw:page draw:name="Summary"><text:p>Bye</text:p></draw:page>'
                "</office:presentation></office:body></office:document-content>"
            )
            with zipfile.ZipFile(odp_path, "w") as zf:
                zf.writestr("content.xml", xml)

            deck = load_deck(odp_path, render_thumbnails=False)
            self.assertEqual(deck.total_slides, 2)
            self.assertEqual(deck.slides[0].title, "Intro")
            self.assertEqual(deck.slides[1].title, "Summary")

    def test_load_pdf_page_count_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "deck.pdf"
            pdf_path.write_bytes(
                b"%PDF-1.4\n1 0 obj << /Type /Pages /Count 3 >>\n2 0 obj << /Type /Page >>\n3 0 obj << /Type /Page >>\n4 0 obj << /Type /Page >>\n"
            )
            deck = load_deck(pdf_path, render_thumbnails=False, which=lambda _: None)
            self.assertEqual(deck.total_slides, 3)

    def test_jump_digits_enter_and_relative_steps(self) -> None:
        mock = MockBackend()
        state = PresentationState(total_slides=25, current_slide=2, jump_mode="digits_enter")
        self.assertEqual(state.jump_to_slide(14, mock), 14)
        self.assertEqual(mock.history, [["1"], ["4"], ["enter"]])

        mock.history.clear()
        state.set_jump_mode("relative_steps")
        self.assertEqual(state.jump_to_slide(11, mock), 11)
        self.assertEqual(mock.history, [["left"], ["left"], ["left"]])

        with self.assertRaises(DeckError):
            state.jump_to_slide(500, mock)

    def test_sync_from_window_updates_slide_bounds(self) -> None:
        state = PresentationState()
        self.assertIsNone(state.total_slides)
        state.sync_from_window(
            WindowInfo(title="Deck.pdf (8 / 32)", parsed_slide=8, parsed_total=32), platform="win32"
        )
        self.assertEqual(state.current_slide, 8)
        self.assertEqual(state.total_slides, 32)

    def test_linux_proc_deck_discovery_and_windows_powerpoint_probe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deck = root / "lecture.pptx"
            deck.write_bytes(b"zip")
            proc_dir = root / "4321"
            (proc_dir / "fd").mkdir(parents=True)
            (proc_dir / "cmdline").write_bytes(
                b"soffice.bin\x00--impress\x00" + str(deck).encode() + b"\x00"
            )
            found = find_open_deck_in_linux_proc(4321, proc_root=root)
            self.assertEqual(found, deck)

            (proc_dir / "cmdline").write_bytes(b"soffice.bin\x00")
            try:
                (proc_dir / "fd" / "15").symlink_to(deck)
            except OSError:
                self.skipTest("Symlink creation requires elevated privileges on Windows")
            self.assertEqual(find_open_deck_in_linux_proc(4321, proc_root=root), deck)

        probe = probe_windows_powerpoint(
            which=lambda name: "powershell.exe",
            run=lambda *a, **kw: SimpleNamespace(
                returncode=0, stdout="CUR=4\nTOTAL=19\nPATH=\n", stderr=""
            ),
        )
        self.assertIsNotNone(probe)
        assert probe is not None
        self.assertEqual((probe.current_slide, probe.total_slides), (4, 19))

    def test_apply_probe_fires_on_change_only_when_modified(self) -> None:
        changes = 0

        def _on_change() -> None:
            nonlocal changes
            changes += 1

        state = PresentationState(auto_discover=False, on_change=_on_change)
        state._apply_probe(AppSlideProbe(current_slide=3, total_slides=10))
        self.assertEqual(changes, 1)
        state._apply_probe(AppSlideProbe(current_slide=3, total_slides=10))
        self.assertEqual(changes, 1)
        state._apply_probe(AppSlideProbe(current_slide=4, total_slides=10))
        self.assertEqual(changes, 2)

    def test_deck_on_thumbs_ready_notifies_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pptx_path = Path(tmp) / "talk.pptx"
            with zipfile.ZipFile(pptx_path, "w") as zf:
                zf.writestr("ppt/slides/slide1.xml", "<p:sld/>")
            deck = load_deck(pptx_path, render_thumbnails=False)
            calls = 0

            def _on_change() -> None:
                nonlocal calls
                calls += 1

            state = PresentationState(deck=deck, auto_discover=False, on_change=_on_change)
            self.assertIsNotNone(deck.on_thumbs_ready)
            assert deck.on_thumbs_ready is not None
            deck.on_thumbs_ready()
            self.assertEqual(calls, 1)
            state.close()

    def test_matches_active_window_for_deck_vs_other_app(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            thumb = Path(tmp) / "slide-01.jpg"
            thumb.write_bytes(b"JPG")
            deck = PresentationDeck(
                source_path=Path(tmp) / "ElectroHub.pptx",
                deck_type="pptx",
                slides=[SlideInfo(number=1, title="Cover", thumbnail_path=thumb)],
                thumbs_ready=True,
            )
            state = PresentationState(deck=deck, auto_discover=False)
            self.assertTrue(
                state.matches_active_window(
                    WindowInfo(title="ElectroHub.pptx — LibreOffice Impress", icon_key="impress")
                )
            )
            self.assertTrue(
                state.matches_active_window(
                    WindowInfo(title="ElectroHub.pptx — Mozilla Firefox", icon_key="browser")
                )
            )
            self.assertFalse(
                state.matches_active_window(
                    WindowInfo(title="OtherTalk.pptx — LibreOffice Impress", icon_key="impress")
                )
            )
            self.assertFalse(state.matches_active_window(WindowInfo(title="foot", icon_key="terminal")))
            self.assertFalse(
                state.matches_active_window(WindowInfo(title="YouTube — Firefox", icon_key="browser"))
            )
            self.assertFalse(state.should_track_action(WindowInfo(title="foot", icon_key="terminal")))
            self.assertTrue(
                state.should_track_action(
                    WindowInfo(title="ElectroHub.pptx — LibreOffice Impress", icon_key="impress")
                )
            )
            state.close()

    def test_identify_slide_from_image_restores_real_slide(self) -> None:
        def make_slide_bmp(slide_idx: int) -> bytes:
            w, h = 32, 18
            buf = bytearray(w * h * 3)
            for y in range(h):
                for x in range(w):
                    bright = (
                        (slide_idx == 1 and y < 6)
                        or (slide_idx == 2 and y >= h - 6)
                        or (slide_idx == 3 and x >= w - 10)
                    )
                    v = 240 if bright else 25
                    i = (y * w + x) * 3
                    buf[i] = buf[i + 1] = buf[i + 2] = v
            return encode_rgb24_bmp(w, h, bytes(buf))

        with tempfile.TemporaryDirectory() as tmp:
            slides = []
            for idx in (1, 2, 3):
                p = Path(tmp) / f"slide-0{idx}.bmp"
                p.write_bytes(make_slide_bmp(idx))
                slides.append(SlideInfo(number=idx, title=f"S{idx}", thumbnail_path=p))
            deck = PresentationDeck(
                source_path=Path(tmp) / "Deck.pptx",
                deck_type="pptx",
                slides=slides,
                thumbs_ready=True,
            )
            state = PresentationState(deck=deck, auto_discover=False, current_slide=1)
            matched = state.identify_slide_from_image(make_slide_bmp(3), "image/bmp")
            self.assertEqual(matched, 3)
            self.assertEqual(state.current_slide, 3)
            state.close()

    def test_is_active_presentation_filters_non_presentation_windows(self) -> None:
        state = PresentationState(auto_discover=False)
        for win in (
            WindowInfo(title="Talk — LibreOffice Impress", icon_key="impress", source="sway"),
            WindowInfo(title="Slides.pptx — PowerPoint", icon_key="powerpoint", source="win32"),
            WindowInfo(title="paper.pdf", icon_key="pdf", source="sway"),
            WindowInfo(title="Pitch - Google Slides — Google Chrome", icon_key="browser", source="sway"),
            WindowInfo(title="deck.pdf — Mozilla Firefox", icon_key="browser", source="sway"),
        ):
            self.assertTrue(state.is_active_presentation(win), f"Expected presenting for {win!r}")

        for win in (
            None,
            WindowInfo(source="unavailable"),
            WindowInfo(title="foot", icon_key="terminal", source="sway"),
            WindowInfo(title="app.py - Code", icon_key="editor", source="sway"),
            WindowInfo(title="YouTube — Mozilla Firefox", icon_key="browser", source="sway"),
        ):
            self.assertFalse(state.is_active_presentation(win), f"Expected non-presenting for {win!r}")

        state.sync_from_window(
            WindowInfo(title="[3/9] tmux", icon_key="terminal", parsed_slide=3, parsed_total=9)
        )
        self.assertEqual(state.current_slide, 1)
        self.assertIsNone(state.total_slides)

    def test_identify_slide_in_impress_editor_chrome_clears_visual_sync(self) -> None:
        def make_slide_bmp(slide_idx: int) -> bytes:
            w, h = 32, 18
            buf = bytearray(w * h * 3)
            for y in range(h):
                for x in range(w):
                    bright = (
                        (slide_idx == 1 and y < 6)
                        or (slide_idx == 2 and y >= h - 6)
                        or (slide_idx == 3 and x >= w - 10)
                    )
                    v = 240 if bright else 25
                    i = (y * w + x) * 3
                    buf[i] = buf[i + 1] = buf[i + 2] = v
            return encode_rgb24_bmp(w, h, bytes(buf))

        def wrap_editor_chrome(slide_idx: int) -> bytes:
            # Place slide pattern inside (0.13..0.80, 0.15..0.94) bordered by dark chrome
            w, h = 100, 100
            buf = bytearray(w * h * 3)
            x0, x1 = int(w * 0.13), int(w * 0.80)
            y0, y1 = int(h * 0.15), int(h * 0.94)
            for y in range(h):
                for x in range(w):
                    v = 15
                    if x0 <= x < x1 and y0 <= y < y1:
                        ry = (y - y0) / (y1 - y0)
                        rx = (x - x0) / (x1 - x0)
                        bright = (
                            (slide_idx == 1 and ry < 0.33)
                            or (slide_idx == 2 and ry >= 0.66)
                            or (slide_idx == 3 and rx >= 0.68)
                        )
                        v = 240 if bright else 25
                    i = (y * w + x) * 3
                    buf[i] = buf[i + 1] = buf[i + 2] = v
            return encode_rgb24_bmp(w, h, bytes(buf))

        with tempfile.TemporaryDirectory() as tmp:
            slides = []
            for idx in (1, 2, 3):
                p = Path(tmp) / f"slide-0{idx}.bmp"
                p.write_bytes(make_slide_bmp(idx))
                slides.append(SlideInfo(number=idx, title=f"S{idx}", thumbnail_path=p))
            deck = PresentationDeck(
                source_path=Path(tmp) / "Deck.odp",
                deck_type="odp",
                slides=slides,
                thumbs_ready=True,
            )
            state = PresentationState(deck=deck, auto_discover=False, current_slide=1)
            state.mark_visual_sync_needed()
            self.assertTrue(state.needs_visual_sync)
            matched = state.identify_slide_from_image(wrap_editor_chrome(2), "image/bmp")
            self.assertEqual(matched, 2)
            self.assertEqual(state.current_slide, 2)
            self.assertFalse(state.needs_visual_sync)
            state.close()

    def test_find_open_deck_in_linux_proc_prefers_matching_window_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            decks = root / "decks"
            decks.mkdir()
            alpha = decks / "Alpha.pptx"
            beta = decks / "Beta.odp"
            gamma = decks / "Gamma.odp"
            for p in (alpha, beta, gamma):
                p.write_bytes(b"zip")
            proc_fd = root / "proc" / "4242" / "fd"
            proc_fd.mkdir(parents=True)
            try:
                os.symlink(str(alpha), proc_fd / "10")
                os.symlink(str(beta), proc_fd / "11")
                os.symlink(str(decks / ".~lock.Gamma.odp#"), proc_fd / "12")
            except OSError:
                self.skipTest("Symlink creation requires elevated privileges on Windows")

            self.assertEqual(
                find_open_deck_in_linux_proc(
                    4242, proc_root=root / "proc", preferred_title="Beta.odp — LibreOffice Impress"
                ),
                beta,
            )
            self.assertEqual(
                find_open_deck_in_linux_proc(
                    4242, proc_root=root / "proc", preferred_title="Presenting: Gamma"
                ),
                gamma,
            )
            self.assertIsNone(
                find_open_deck_in_linux_proc(
                    4242, proc_root=root / "proc", preferred_title="Unopened.pptx — LibreOffice"
                )
            )

    def test_switching_between_two_decks_uses_cache_and_isolates_public_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = root / "Pres1.pptx"
            p2 = root / "Pres2.pptx"
            for path, count in ((p1, 2), (p2, 4)):
                with zipfile.ZipFile(path, "w") as zf:
                    for idx in range(1, count + 1):
                        zf.writestr(
                            f"ppt/slides/slide{idx}.xml",
                            f'<p:sld xmlns:p="http://p" xmlns:a="http://a"><a:t>{path.stem} {idx}</a:t></p:sld>',
                        )

            state = PresentationState(auto_discover=True)
            try:
                state._apply_probe(AppSlideProbe(deck_path=p1))
                assert state.deck is not None
                d1 = state.deck
                state.apply_action("next")
                self.assertEqual(state.current_slide, 2)

                # Switch to Pres2 -> resets slide to 1, marks visual sync needed, new deck_id
                state._apply_probe(AppSlideProbe(deck_path=p2))
                assert state.deck is not None
                d2 = state.deck
                self.assertNotEqual(d1.deck_id, d2.deck_id)
                self.assertEqual(state.current_slide, 1)
                self.assertEqual(state.total_slides, 4)
                self.assertTrue(state.needs_visual_sync)

                # Different unmatched presentation hides Pres2's deck/slides
                other_win = WindowInfo(title="Google Slides — Firefox", icon_key="browser")
                pub_other = state.to_public_dict(window=other_win)
                self.assertEqual(pub_other["deck_id"], 0)
                self.assertIsNone(pub_other["deck_name"])
                self.assertEqual(pub_other["preview_source"], "live")

                # Switch back to Pres1 -> hits deck cache cleanly without re-creating object
                state._apply_probe(AppSlideProbe(deck_path=p1))
                self.assertIs(state.deck, d1)
                self.assertEqual(state.total_slides, 2)
            finally:
                state.close()

    def test_rejects_oversized_xml_zip_member(self) -> None:
        from slider import deck_parsers

        with tempfile.TemporaryDirectory() as tmp:
            odp = Path(tmp) / "huge.odp"
            with zipfile.ZipFile(odp, "w") as zf:
                zf.writestr(
                    "content.xml",
                    '<office:document-content xmlns:office="urn:o"><office:body><office:presentation><draw:page xmlns:draw="urn:d" draw:name="Big"/></office:presentation></office:body></office:document-content>',
                )
            with (
                patch.object(deck_parsers, "_MAX_XML_MEMBER_BYTES", 32),
                self.assertRaises(DeckError),
            ):
                load_deck(odp, render_thumbnails=False)

    def test_extracts_speaker_notes_from_pptx_and_odp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pptx_path = Path(tmp) / "talk.pptx"
            with zipfile.ZipFile(pptx_path, "w") as zf:
                zf.writestr(
                    "ppt/slides/slide1.xml",
                    '<p:sld xmlns:p="http://p" xmlns:a="http://a"><a:t>Opening</a:t></p:sld>',
                )
                zf.writestr(
                    "ppt/slides/_rels/slide1.xml.rels",
                    (
                        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" '
                        'Target="../notesSlides/notesSlide1.xml"/>'
                        "</Relationships>"
                    ),
                )
                zf.writestr(
                    "ppt/notesSlides/notesSlide1.xml",
                    (
                        '<p:notes xmlns:p="http://p" xmlns:a="http://a">'
                        "<p:cSld><p:spTree>"
                        '<p:sp><p:nvSpPr><p:nvPr><p:ph type="body"/></p:nvPr></p:nvSpPr>'
                        "<p:txBody><a:p><a:r><a:t>Greet audience</a:t></a:r></a:p>"
                        "<a:p><a:r><a:t>Pause on KPI</a:t></a:r></a:p></p:txBody></p:sp>"
                        '<p:sp><p:nvSpPr><p:nvPr><p:ph type="sldNum"/></p:nvPr></p:nvSpPr>'
                        "<p:txBody><a:p><a:r><a:t>1</a:t></a:r></a:p></p:txBody></p:sp>"
                        "</p:spTree></p:cSld></p:notes>"
                    ),
                )
                zf.writestr(
                    "ppt/slides/slide2.xml",
                    '<p:sld xmlns:p="http://p" xmlns:a="http://a"><a:t>Next</a:t></p:sld>',
                )

            pptx_deck = load_deck(pptx_path, render_thumbnails=False)
            self.assertEqual(pptx_deck.slides[0].notes, "Greet audience\nPause on KPI")
            self.assertEqual(pptx_deck.slides[1].notes, "")

            pres_state = PresentationState(deck=pptx_deck, auto_discover=False)
            win = WindowInfo(title="talk.pptx — LibreOffice Impress", icon_key="impress")
            pub1 = pres_state.to_public_dict(window=win)
            self.assertEqual(pub1["current_notes"], "Greet audience\nPause on KPI")
            pres_state.apply_action("next")
            self.assertEqual(pres_state.get_current_notes(win), "")
            pptx_deck.close()

            odp_path = Path(tmp) / "deck.odp"
            odp_xml = (
                '<office:document-content xmlns:office="urn:o" xmlns:draw="urn:d" '
                'xmlns:text="urn:t" xmlns:presentation="urn:p">'
                "<office:body><office:presentation>"
                '<draw:page draw:name="">'
                "<presentation:notes>"
                '<draw:frame presentation:class="notes"><draw:text-box>'
                "<text:p>Explain diagram</text:p><text:p>Mention SLA</text:p>"
                "</draw:text-box></draw:frame>"
                '<draw:frame presentation:class="page-number"><draw:text-box>'
                "<text:p><text:page-number>1</text:page-number></text:p>"
                "</draw:text-box></draw:frame>"
                "</presentation:notes>"
                "<draw:frame><draw:text-box><text:p>Actual Slide Title</text:p></draw:text-box></draw:frame>"
                "</draw:page>"
                "</office:presentation></office:body></office:document-content>"
            )
            with zipfile.ZipFile(odp_path, "w") as zf:
                zf.writestr("content.xml", odp_xml)
            odp_deck = load_deck(odp_path, render_thumbnails=False)
            self.assertEqual(odp_deck.slides[0].title, "Actual Slide Title")
            self.assertEqual(odp_deck.slides[0].notes, "Explain diagram\nMention SLA")

    def test_browser_pdf_title_discovery_xbel_and_auto_relative_jump(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            home_dir = tmp_path / "home"
            downloads = home_dir / "Downloads"
            downloads.mkdir(parents=True)

            # PDF whose embedded /Title differs from filename (hides '.pdf' in Firefox/Chrome title bar).
            titled_pdf = downloads / "lecture04_final.pdf"
            titled_pdf.write_bytes(
                b"%PDF-1.4\n1 0 obj << /Title (Distributed Systems) >>\n"
                b"2 0 obj << /Type /Page >>\n3 0 obj << /Type /Page >>\n4 0 obj << /Type /Page >>\n"
            )
            utf16_pdf = downloads / "unicode_deck.pdf"
            utf16_bytes = "Архітектура".encode("utf-16-be")
            utf16_pdf.write_bytes(
                b"%PDF-1.4\n1 0 obj << /Title (\xfe\xff"
                + utf16_bytes
                + b") >>\n2 0 obj << /Type /Page >>\n"
            )

            # XDG recently-used.xbel outside ~/Downloads
            notes_dir = tmp_path / "talks"
            notes_dir.mkdir()
            xbel_pdf = notes_dir / "pitch deck.pdf"
            xbel_pdf.write_bytes(b"%PDF-1.4\n1 0 obj << /Type /Page >>\n2 0 obj << /Type /Page >>\n")
            xbel_file = tmp_path / "recently-used.xbel"
            xbel_file.write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                f'<xbel version="1.0"><bookmark href="{xbel_pdf.as_uri()}"/></xbel>\n',
                encoding="utf-8",
            )

            # 1) Explicit .pdf in Chrome title found in XDG recent bookmarks
            chrome_win = WindowInfo(
                title="pitch deck.pdf - Google Chrome", app_id="google-chrome", icon_key="pdf"
            )
            self.assertEqual(
                find_open_deck_for_browser(
                    chrome_win, platform="linux", home_dir=home_dir, xbel_path=xbel_file
                ),
                xbel_pdf,
            )

            # 2) Hidden '.pdf' via PDF /Title metadata in Firefox Presentation Mode
            ff_titled_win = WindowInfo(
                title="Distributed Systems — Mozilla Firefox", app_id="firefox", icon_key="browser"
            )
            self.assertEqual(
                find_open_deck_for_browser(
                    ff_titled_win,
                    platform="win32",
                    home_dir=home_dir,
                    xbel_path=tmp_path / "missing.xbel",
                ),
                titled_pdf,
            )

            ff_unicode_win = WindowInfo(
                title="Архітектура — Mozilla Firefox", app_id="firefox", icon_key="browser"
            )
            self.assertEqual(
                find_open_deck_for_browser(
                    ff_unicode_win,
                    platform="linux",
                    home_dir=home_dir,
                    xbel_path=tmp_path / "missing.xbel",
                ),
                utf16_pdf,
            )

            # 3) Unrelated browser tab must NOT match any deck
            yt_win = WindowInfo(title="YouTube — Mozilla Firefox", app_id="firefox", icon_key="browser")
            self.assertIsNone(
                find_open_deck_for_browser(
                    yt_win, platform="linux", home_dir=home_dir, xbel_path=xbel_file
                )
            )

            # 4) Loading titled PDF sets deck_title and enables is_active_presentation + auto relative_steps jump
            loaded_pdf = load_deck(titled_pdf, render_thumbnails=False, which=lambda _: None)
            self.assertEqual(loaded_pdf.deck_title, "Distributed Systems")
            state = PresentationState(deck=loaded_pdf, jump_mode_auto=True, auto_discover=False)
            self.assertTrue(state.is_active_presentation(ff_titled_win))
            pub = state.to_public_dict(window=ff_titled_win)
            self.assertEqual(pub["jump_mode"], "relative_steps")
            self.assertEqual(pub["total_slides"], 3)

            mock = MockBackend()
            self.assertEqual(state.jump_to_slide(3, mock), 3)
            self.assertEqual(mock.history, [["right"], ["right"]])

            # User explicitly overrides jump_mode -> auto-switch locks off
            state.set_jump_mode("digits_enter", lock=True)
            self.assertEqual(state.to_public_dict(window=chrome_win)["jump_mode"], "digits_enter")
            loaded_pdf.close()

    def test_windows_powerpoint_explicit_deck_still_syncs_current_slide(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pptx_path = Path(tmp) / "Talk.pptx"
            with zipfile.ZipFile(pptx_path, "w") as zf:
                for idx in (1, 2, 3):
                    zf.writestr(
                        f"ppt/slides/slide{idx}.xml",
                        f'<p:sld xmlns:p="http://p" xmlns:a="http://a"><a:t>S{idx}</a:t></p:sld>',
                    )
            deck = load_deck(pptx_path, render_thumbnails=False)
            state = PresentationState(deck=deck, auto_discover=True)
            win = WindowInfo(
                title="PowerPoint Slide Show - [Talk.pptx]", app_id="POWERPNT.EXE", icon_key="powerpoint"
            )
            called = threading.Event()

            def fake_probe() -> AppSlideProbe:
                called.set()
                return AppSlideProbe(current_slide=3, total_slides=3, deck_path=pptx_path)

            with patch("slider.presentation.probe_windows_powerpoint", side_effect=fake_probe):
                state.sync_from_window(win, platform="win32")
                self.assertTrue(called.wait(timeout=2.0))
                # Wait briefly for _apply_probe after fake_probe returns
                self.assertTrue(wait_until(lambda: state.current_slide == 3, timeout=1.0))
            self.assertEqual(state.current_slide, 3)
            self.assertEqual(state.total_slides, 3)
            deck.close()

    def test_deck_get_signatures_is_thread_safe_and_handles_multiple_slides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            slides: list[SlideInfo] = []
            for idx in range(1, 6):
                thumb = Path(tmp) / f"slide-{idx}.bmp"
                row = bytes([(idx * 40) & 0xFF] * 3) * 16
                thumb.write_bytes(encode_rgb24_bmp(16, 9, row * 9))
                slides.append(SlideInfo(number=idx, title=f"Slide {idx}", thumbnail_path=thumb))
            deck = PresentationDeck(source_path=Path(tmp) / "deck.pdf", deck_type="pdf", slides=slides)
            results: list[int] = []
            lock = threading.Lock()

            def _worker() -> None:
                sigs = deck.get_signatures()
                with lock:
                    results.append(len(sigs))

            threads = [threading.Thread(target=_worker) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=3.0)
            self.assertEqual(results, [5, 5, 5, 5])
            deck.close()

    def test_load_deck_prewarms_signatures_during_background_thumbnail_render(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "talk.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n/Type /Page\n")
            thumb_bmp = encode_rgb24_bmp(16, 9, b"\xaa\xbb\xcc" * (16 * 9))

            def fake_which(name: str) -> str | None:
                if name in ("pdfinfo", "pdftoppm"):
                    return f"/usr/bin/{name}"
                return None

            def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
                if cmd[0].endswith("pdfinfo"):
                    return SimpleNamespace(returncode=0, stdout="Pages: 2\nTitle: Demo\n", stderr="")
                if cmd[0].endswith("pdftoppm"):
                    prefix = Path(cmd[-1])
                    (prefix.parent / f"{prefix.name}-1.jpg").write_bytes(thumb_bmp)
                    (prefix.parent / f"{prefix.name}-2.jpg").write_bytes(thumb_bmp)
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                return SimpleNamespace(returncode=1, stdout="", stderr="")

            deck = load_deck(
                pdf_path,
                render_thumbnails=True,
                async_thumbnails=False,
                which=fake_which,
                run=fake_run,
            )
            try:
                self.assertTrue(deck.thumbs_ready)
                self.assertFalse(deck.thumbs_loading)
                self.assertEqual(len(deck._signatures), 2)
                self.assertIsNotNone(deck._signatures[0])
                self.assertIsNotNone(deck._signatures[1])
            finally:
                deck.close()

    def test_load_deck_disk_cache_hits_invalidates_on_change_and_prunes_lru(self) -> None:
        from slider import deck_parsers

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_root = root / "cache"
            pdf_path = root / "slides.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n/Type /Page\n")
            thumb_bmp = encode_rgb24_bmp(16, 9, b"\x22\x44\x66" * (16 * 9))
            pdftoppm_calls = 0

            def fake_which(name: str) -> str | None:
                return f"/usr/bin/{name}" if name in ("pdfinfo", "pdftoppm") else None

            def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
                nonlocal pdftoppm_calls
                if cmd[0].endswith("pdfinfo"):
                    return SimpleNamespace(
                        returncode=0, stdout="Pages: 2\nTitle: CachedTalk\n", stderr=""
                    )
                if cmd[0].endswith("pdftoppm"):
                    pdftoppm_calls += 1
                    prefix = Path(cmd[-1])
                    (prefix.parent / f"{prefix.name}-1.jpg").write_bytes(thumb_bmp)
                    (prefix.parent / f"{prefix.name}-2.jpg").write_bytes(thumb_bmp)
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                return SimpleNamespace(returncode=1, stdout="", stderr="")

            # First load renders thumbnails + persists cache entry
            d1 = load_deck(
                pdf_path,
                render_thumbnails=True,
                async_thumbnails=False,
                cache_dir=cache_root,
                which=fake_which,
                run=fake_run,
            )
            self.assertEqual(pdftoppm_calls, 1)
            self.assertTrue(d1.thumbs_ready)
            self.assertIsNotNone(d1.get_thumbnail_bytes(1))
            d1.close()

            # Second load with identical file metadata hits disk cache (no extra pdftoppm!)
            d2 = load_deck(
                pdf_path,
                render_thumbnails=True,
                async_thumbnails=False,
                cache_dir=cache_root,
                which=fake_which,
                run=fake_run,
            )
            self.assertEqual(pdftoppm_calls, 1)
            self.assertTrue(d2.thumbs_ready)
            self.assertEqual(d2.get_thumbnail_bytes(2), thumb_bmp)
            self.assertEqual(len(d2._signatures), 2)
            d2.close()

            # Modify file size & mtime -> invalidates disk cache and re-renders
            pdf_path.write_bytes(b"%PDF-1.4\n%updated\n/Type /Page\n")
            new_ns = time.time_ns() + 10_000_000_000
            os.utime(pdf_path, ns=(new_ns, new_ns))
            d3 = load_deck(
                pdf_path,
                render_thumbnails=True,
                async_thumbnails=False,
                cache_dir=cache_root,
                which=fake_which,
                run=fake_run,
            )
            self.assertEqual(pdftoppm_calls, 2)
            d3.close()

            # LRU prune keeps only max_entries most recent directories
            old_dir = cache_root / "stale-entry"
            old_dir.mkdir(parents=True, exist_ok=True)
            (old_dir / "manifest.json").write_text('{"last_used_at": 1.0}', encoding="utf-8")
            deck_parsers._prune_deck_cache(cache_root, max_entries=2)
            remaining = [p for p in cache_root.iterdir() if p.is_dir()]
            self.assertEqual(len(remaining), 2)
            self.assertFalse(old_dir.exists())

    def test_windows_pptx_and_pdf_thumbnails_without_pdftoppm(self) -> None:
        from slider import deck_parsers

        # Capability table across Linux vs Windows
        self.assertTrue(
            deck_parsers._can_render_thumbnails(
                ".pptx",
                which=lambda n: "powershell.exe" if n == "powershell.exe" else None,
                platform="win32",
            )
        )
        self.assertTrue(
            deck_parsers._can_render_thumbnails(
                ".pdf",
                which=lambda n: "powershell.exe" if n == "powershell.exe" else None,
                platform="win32",
            )
        )
        self.assertFalse(
            deck_parsers._can_render_thumbnails(
                ".pptx",
                which=lambda _n: None,
                platform="linux",
            )
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pptx_path = root / "windows-deck.pptx"
            with zipfile.ZipFile(pptx_path, "w") as zf:
                zf.writestr(
                    "ppt/slides/slide1.xml",
                    '<p:sld xmlns:p="http://p" xmlns:a="http://a"><a:t>Intro</a:t></p:sld>',
                )
                zf.writestr(
                    "ppt/slides/slide2.xml",
                    '<p:sld xmlns:p="http://p" xmlns:a="http://a"><a:t>Demo</a:t></p:sld>',
                )
            thumb_bmp = encode_rgb24_bmp(16, 9, b"\x33\x66\x99" * (16 * 9))
            seen_envs: list[dict[str, str]] = []
            render_gate = threading.Event()
            render_started = threading.Event()

            def win_which(name: str) -> str | None:
                if name == "powershell.exe":
                    return "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"
                return None

            def fake_ppt_run(_cmd: list[str], **kwargs: object) -> SimpleNamespace:
                env = kwargs.get("env")
                self.assertIsInstance(env, dict)
                if not isinstance(env, dict):
                    return SimpleNamespace(returncode=1, stdout="", stderr="missing env")
                seen_envs.append(dict(env))
                render_started.set()
                render_gate.wait(timeout=3.0)
                out_dir = Path(env["SLIDER_EXPORT_DIR"])
                (out_dir / "slide-1.jpg").write_bytes(thumb_bmp)
                (out_dir / "slide-2.jpg").write_bytes(thumb_bmp)
                return SimpleNamespace(returncode=0, stdout="EXPORTED=2\n", stderr="")

            ready_event = threading.Event()
            deck = load_deck(
                pptx_path,
                render_thumbnails=True,
                async_thumbnails=True,
                use_disk_cache=False,
                on_thumbs_ready=ready_event.set,
                platform="win32",
                which=win_which,
                run=fake_ppt_run,
            )
            try:
                self.assertTrue(render_started.wait(timeout=2.0))
                # While PowerPoint COM is exporting, thumbs_loading must be True for the UI loader
                self.assertTrue(deck.thumbs_loading)
                self.assertFalse(deck.thumbs_ready)
                render_gate.set()
                self.assertTrue(ready_event.wait(timeout=3.0))
                self.assertTrue(deck.thumbs_ready)
                self.assertFalse(deck.thumbs_loading)
                self.assertEqual(deck.get_thumbnail_bytes(1), thumb_bmp)
                self.assertEqual(deck.get_thumbnail_bytes(2), thumb_bmp)
                self.assertEqual(Path(seen_envs[0]["SLIDER_EXPORT_DECK"]), pptx_path.resolve())
                self.assertEqual(len(deck._signatures), 2)
            finally:
                deck.close()

            # Windows PDF via WinRT PdfDocument when pdftoppm is absent
            pdf_path = root / "win-talk.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n/Type /Page\n/Type /Page\n")
            pdf_envs: list[dict[str, str]] = []

            def fake_winrt_pdf_run(_cmd: list[str], **kwargs: object) -> SimpleNamespace:
                env = kwargs.get("env")
                self.assertIsInstance(env, dict)
                if not isinstance(env, dict):
                    return SimpleNamespace(returncode=1, stdout="", stderr="missing env")
                pdf_envs.append(dict(env))
                out_dir = Path(env["SLIDER_EXPORT_DIR"])
                (out_dir / "slide-1.jpg").write_bytes(thumb_bmp)
                (out_dir / "slide-2.jpg").write_bytes(thumb_bmp)
                return SimpleNamespace(returncode=0, stdout="EXPORTED=2\n", stderr="")

            pdf_deck = load_deck(
                pdf_path,
                render_thumbnails=True,
                async_thumbnails=False,
                use_disk_cache=False,
                platform="win32",
                which=win_which,
                run=fake_winrt_pdf_run,
            )
            try:
                self.assertTrue(pdf_deck.thumbs_ready)
                self.assertFalse(pdf_deck.thumbs_loading)
                self.assertEqual(pdf_deck.get_thumbnail_bytes(1), thumb_bmp)
                self.assertEqual(Path(pdf_envs[0]["SLIDER_EXPORT_PDF"]), pdf_path.resolve())
            finally:
                pdf_deck.close()

            # Windows .pptx falls back to LibreOffice + WinRT PDF if PowerPoint COM fails
            def win_lo_which(name: str) -> str | None:
                if name == "powershell.exe":
                    return "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"
                if name == "soffice":
                    return "C:\\Program Files\\LibreOffice\\program\\soffice.com"
                return None

            fallback_calls: list[str] = []

            def fake_fallback_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
                env = kwargs.get("env")
                if (
                    cmd[0].endswith("powershell.exe")
                    and isinstance(env, dict)
                    and "SLIDER_EXPORT_DECK" in env
                ):
                    fallback_calls.append("ppt_com_fail")
                    return SimpleNamespace(returncode=1, stdout="", stderr="COM unavailable")
                if cmd[0].endswith("soffice.com"):
                    fallback_calls.append("soffice")
                    out_dir = Path(cmd[cmd.index("--outdir") + 1])
                    (out_dir / f"{pptx_path.stem}.pdf").write_bytes(b"%PDF-1.4\n")
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if (
                    cmd[0].endswith("powershell.exe")
                    and isinstance(env, dict)
                    and "SLIDER_EXPORT_PDF" in env
                ):
                    fallback_calls.append("winrt_pdf")
                    out_dir = Path(env["SLIDER_EXPORT_DIR"])
                    (out_dir / "slide-1.jpg").write_bytes(thumb_bmp)
                    (out_dir / "slide-2.jpg").write_bytes(thumb_bmp)
                    return SimpleNamespace(returncode=0, stdout="EXPORTED=2\n", stderr="")
                return SimpleNamespace(returncode=1, stdout="", stderr="")

            fb_deck = load_deck(
                pptx_path,
                render_thumbnails=True,
                async_thumbnails=False,
                use_disk_cache=False,
                platform="win32",
                which=win_lo_which,
                run=fake_fallback_run,
            )
            try:
                self.assertEqual(fallback_calls, ["ppt_com_fail", "soffice", "winrt_pdf"])
                self.assertTrue(fb_deck.thumbs_ready)
                self.assertEqual(fb_deck.get_thumbnail_bytes(2), thumb_bmp)
            finally:
                fb_deck.close()

    def test_deck_discovery_browser_xbel_proc_tree_and_powerpoint_edge_cases(self) -> None:
        from slider.deck_discovery import (
            _collect_proc_tree_candidates,
            _recent_xbel_decks,
            _title_matches_candidate,
        )
        from slider.window_info import WindowInfo

        # Title matching edges
        self.assertFalse(_title_matches_candidate("new tab", "New Tab"))
        self.assertFalse(_title_matches_candidate("talk", ""))
        self.assertTrue(_title_matches_candidate("quarterly roadmap", "Quarterly Roadmap"))
        self.assertTrue(
            _title_matches_candidate("notes - architecture review 2026", "Architecture Review")
        )
        self.assertFalse(_title_matches_candidate("notes", "Architecture Review"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = root / "Documents"
            docs.mkdir()
            pdf_deck = docs / "roadmap-slides.pdf"
            pdf_deck.write_bytes(b"%PDF-1.4\n/Title (Annual Architecture Deck)\n%%EOF\n")
            odp_deck = docs / "SprintReview.odp"
            odp_deck.write_bytes(b"PK\x03\x04")

            # _recent_xbel_decks parses file:// bookmarks in reverse recency order
            xbel = root / "recently-used.xbel"
            xbel.write_text(
                f'<xbel><bookmark href="{odp_deck.as_uri()}"/><bookmark href="{pdf_deck.as_uri()}"/>'
                '<bookmark href="file:///nonexistent/missing.pdf"/></xbel>',
                encoding="utf-8",
            )
            recent = _recent_xbel_decks(xbel)
            self.assertEqual(recent, [pdf_deck, odp_deck])

            # Browser discovery: generic tab returns None; PDF metadata title & filename match cleanly
            self.assertIsNone(
                find_open_deck_for_browser(
                    WindowInfo(title="New Tab — Mozilla Firefox", icon_key="browser"),
                    platform="linux",
                    home_dir=root,
                    xbel_path=xbel,
                )
            )
            found_by_pdf_title = find_open_deck_for_browser(
                WindowInfo(title="Annual Architecture Deck — Mozilla Firefox", icon_key="browser"),
                platform="linux",
                home_dir=root,
                xbel_path=xbel,
            )
            self.assertEqual(found_by_pdf_title, pdf_deck)

            found_by_folder_name = find_open_deck_for_browser(
                WindowInfo(title="SprintReview.odp — Chromium", icon_key="browser"),
                platform="win32",
                home_dir=root,
                xbel_path=root / "missing.xbel",
            )
            self.assertEqual(found_by_folder_name, odp_deck)

            # _collect_proc_tree_candidates follows /proc/<pid>/task/<tid>/children & cmdline
            proc_root = root / "proc"
            parent_dir = proc_root / "100" / "task" / "100"
            child_dir = proc_root / "200"
            parent_dir.mkdir(parents=True)
            child_dir.mkdir(parents=True)
            (parent_dir / "children").write_text("200\n", encoding="utf-8")
            (child_dir / "cmdline").write_bytes(f"soffice\x00{odp_deck}\x00".encode())
            tree_cands = _collect_proc_tree_candidates(100, proc_root)
            self.assertEqual(tree_cands, [odp_deck])

            # find_open_deck_in_linux_proc preferred_title folder fallback
            self.assertIsNone(find_open_deck_in_linux_proc(0, proc_root=proc_root))
            found_folder = find_open_deck_in_linux_proc(
                100,
                proc_root=proc_root,
                preferred_title="roadmap-slides.pdf — Viewer",
                search_dirs=(docs,),
                home_dir=root,
            )
            self.assertEqual(found_folder, pdf_deck)

        # probe_windows_powerpoint error / missing / https OneDrive filtering paths
        self.assertIsNone(probe_windows_powerpoint(which=lambda _n: None))
        self.assertIsNone(
            probe_windows_powerpoint(
                which=lambda n: "powershell.exe" if n == "powershell.exe" else None,
                run=lambda *_a, **_kw: (_ for _ in ()).throw(OSError("spawn failed")),
            )
        )
        self.assertIsNone(
            probe_windows_powerpoint(
                which=lambda n: "powershell.exe" if n == "powershell.exe" else None,
                run=lambda *_a, **_kw: SimpleNamespace(returncode=1, stdout="", stderr="err"),
            )
        )
        http_probe = probe_windows_powerpoint(
            which=lambda n: "powershell.exe" if n == "powershell.exe" else None,
            run=lambda *_a, **_kw: SimpleNamespace(
                returncode=0,
                stdout="CUR=2\nTOTAL=5\nPATH=https://onedrive.live.com/deck.pptx\n",
                stderr="",
            ),
        )
        self.assertIsNotNone(http_probe)
        assert http_probe is not None
        self.assertEqual(http_probe.current_slide, 2)
        self.assertEqual(http_probe.total_slides, 5)
        self.assertIsNone(http_probe.deck_path)

    def test_deck_cache_key_detects_same_name_content_edit_and_hot_reloads_live_deck(self) -> None:
        import os

        from slider.deck_parsers import deck_cache_key
        from slider.presentation import AppSlideProbe

        def _write_pptx(dest: Path, slide_titles: list[str]) -> None:
            with zipfile.ZipFile(dest, "w") as zf:
                for idx, title in enumerate(slide_titles, start=1):
                    zf.writestr(
                        f"ppt/slides/slide{idx}.xml",
                        f'<p:sld xmlns:p="http://p" xmlns:a="http://a"><a:t>{title}</a:t></p:sld>',
                    )

        with tempfile.TemporaryDirectory() as tmp:
            deck_path = Path(tmp) / "same_name.pptx"
            _write_pptx(deck_path, ["Intro", "Agenda"])
            st_before = deck_path.stat()
            key_v1 = deck_cache_key(deck_path)
            self.assertIsNotNone(key_v1)

            # Edit slide content with same filename AND force identical mtime to test content hashing.
            _write_pptx(deck_path, ["Intro", "Changed"])
            os.utime(deck_path, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
            key_v2 = deck_cache_key(deck_path)
            self.assertIsNotNone(key_v2)
            self.assertNotEqual(key_v1, key_v2)

            # Live same-file hot-reload for auto-discovered deck when new slides are added.
            changes = threading.Event()
            pres = PresentationState(auto_discover=False, on_change=changes.set)
            with patch(
                "slider.presentation.load_deck",
                side_effect=lambda p, **kw: load_deck(p, render_thumbnails=False, use_disk_cache=False),
            ):
                pres._apply_probe(AppSlideProbe(deck_path=deck_path, current_slide=2))
                self.assertIsNotNone(pres.deck)
                assert pres.deck is not None
                first_id = pres.deck.deck_id
                self.assertEqual(pres.total_slides, 2)
                self.assertEqual(pres.current_slide, 2)

                # Save a 3rd slide to the exact same filename (size + mtime change).
                changes.clear()
                _write_pptx(deck_path, ["Intro", "Changed", "Brand New Slide"])
                st_after = deck_path.stat()
                os.utime(deck_path, ns=(st_after.st_atime_ns, st_after.st_mtime_ns + 5_000_000))

                pres._apply_probe(AppSlideProbe(deck_path=deck_path))
                self.assertIsNotNone(pres.deck)
                assert pres.deck is not None
                self.assertNotEqual(pres.deck.deck_id, first_id)
                self.assertEqual(pres.total_slides, 3)
                # Keeps presenter's current slide clamped instead of resetting back to slide 1.
                self.assertEqual(pres.current_slide, 2)
                self.assertTrue(changes.is_set())

                # Also verify explicit --deck hot-reloads via sync_from_window when modified on disk.
                explicit_deck = load_deck(deck_path, render_thumbnails=False, use_disk_cache=False)
                explicit_changed = threading.Event()
                explicit_pres = PresentationState(
                    deck=explicit_deck, auto_discover=False, on_change=explicit_changed.set
                )
                prev_explicit_id = explicit_deck.deck_id
                _write_pptx(deck_path, ["Intro", "Changed", "Brand New Slide", "Slide Four"])
                st_four = deck_path.stat()
                os.utime(deck_path, ns=(st_four.st_atime_ns, st_four.st_mtime_ns + 10_000_000))
                explicit_pres._last_stamp_check_at = 0.0
                win = WindowInfo(title="same_name.pptx — LibreOffice Impress", icon_key="impress")
                explicit_pres.sync_from_window(win)
                self.assertTrue(explicit_changed.wait(timeout=3.0))
                assert explicit_pres.deck is not None
                self.assertNotEqual(explicit_pres.deck.deck_id, prev_explicit_id)
                self.assertEqual(explicit_pres.total_slides, 4)
                explicit_pres.close()
            pres.close()


if __name__ == "__main__":
    unittest.main()
