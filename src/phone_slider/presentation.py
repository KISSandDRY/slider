"""Slide deck introspection (.pptx/.odp/.pdf), thumbnail generation, and slide state."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import logging
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

from .backends.base import InputBackend
from .config import VALID_JUMP_MODES
from .window_info import WindowInfo

logger = logging.getLogger(__name__)

_PPTX_SLIDE_RE = re.compile(r"^ppt/slides/slide(\d+)\.xml$")
_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page\b(?!s)")
_PDFINFO_PAGES_RE = re.compile(r"^Pages:\s+(\d+)", re.MULTILINE)


class DeckError(ValueError):
    """Raised when a presentation deck file cannot be read or parsed."""


@dataclass(slots=True)
class SlideInfo:
    """Metadata for a single slide/page in the overview grid."""

    number: int
    title: str = ""
    thumbnail_path: Path | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "title": self.title or f"Slide {self.number}",
            "has_thumbnail": self.thumbnail_path is not None and self.thumbnail_path.is_file(),
        }


@dataclass
class PresentationDeck:
    """Loaded deck metadata plus optional temporary rendered slide thumbnails."""

    source_path: Path
    deck_type: str
    slides: list[SlideInfo]
    _thumb_dir: tempfile.TemporaryDirectory[str] | None = None
    thumbs_ready: bool = False

    @property
    def total_slides(self) -> int:
        return len(self.slides)

    def get_thumbnail_bytes(self, slide_number: int) -> bytes | None:
        if not (1 <= slide_number <= len(self.slides)):
            return None
        path = self.slides[slide_number - 1].thumbnail_path
        if path is None or not path.is_file():
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None

    def close(self) -> None:
        if self._thumb_dir is not None:
            self._thumb_dir.cleanup()
            self._thumb_dir = None


def _extract_pptx_slides(path: Path) -> list[SlideInfo]:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            numbered: list[tuple[int, str]] = []
            for name in zf.namelist():
                match = _PPTX_SLIDE_RE.match(name)
                if match:
                    numbered.append((int(match.group(1)), name))
            numbered.sort(key=lambda item: item[0])
            if not numbered:
                raise DeckError(f"No slides found inside PPTX archive: {path}")

            slides: list[SlideInfo] = []
            for idx, (_, member) in enumerate(numbered, start=1):
                title = ""
                try:
                    xml_bytes = zf.read(member)
                    root = ET.fromstring(xml_bytes)
                    texts = [
                        elem.text.strip()
                        for elem in root.iter()
                        if elem.tag.endswith("}t") and elem.text and elem.text.strip()
                    ]
                    if texts:
                        title = " ".join(texts[:2])[:80]
                except ET.ParseError:
                    pass
                slides.append(SlideInfo(number=idx, title=title))
            return slides
    except zipfile.BadZipFile as exc:
        raise DeckError(f"Invalid PPTX file {path}: {exc}") from exc


def _extract_odp_slides(path: Path) -> list[SlideInfo]:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "content.xml" not in zf.namelist():
                raise DeckError(f"Missing content.xml in ODP archive: {path}")
            root = ET.fromstring(zf.read("content.xml"))
    except (zipfile.BadZipFile, ET.ParseError) as exc:
        raise DeckError(f"Invalid ODP file {path}: {exc}") from exc

    pages = [elem for elem in root.iter() if elem.tag.endswith("}page")]
    if not pages:
        raise DeckError(f"No <draw:page> slides found in ODP file: {path}")

    slides: list[SlideInfo] = []
    for idx, page in enumerate(pages, start=1):
        title = ""
        for attr_key, attr_val in page.attrib.items():
            if attr_key.endswith("}name") and attr_val.strip():
                title = attr_val.strip()
                break
        if not title:
            for child in page.iter():
                if child.tag.endswith("}p") and child.text and child.text.strip():
                    title = child.text.strip()[:80]
                    break
        slides.append(SlideInfo(number=idx, title=title))
    return slides


def _count_pdf_pages(
    path: Path,
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> int:
    pdfinfo = which("pdfinfo")
    if pdfinfo:
        try:
            res = run(
                [pdfinfo, str(path)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res.returncode == 0:
                match = _PDFINFO_PAGES_RE.search(res.stdout)
                if match:
                    return max(1, int(match.group(1)))
        except (OSError, subprocess.SubprocessError):
            pass

    raw = path.read_bytes()
    count = len(_PDF_PAGE_RE.findall(raw))
    if count <= 0:
        raise DeckError(f"Could not determine page count for PDF: {path}")
    return count


def _render_pdf_thumbnails(
    pdf_path: Path,
    deck: PresentationDeck,
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    pdftoppm = which("pdftoppm")
    if not pdftoppm or deck._thumb_dir is None:
        return
    prefix = Path(deck._thumb_dir.name) / "slide"
    try:
        res = run(
            [pdftoppm, "-jpeg", "-scale-to", "320", str(pdf_path), str(prefix)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if res.returncode != 0:
            logger.debug("pdftoppm thumbnail generation failed: %s", res.stderr.strip())
            return
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("pdftoppm execution failed: %s", exc)
        return

    generated = sorted(Path(deck._thumb_dir.name).glob("slide-*.jpg"))
    for slide, jpg in zip(deck.slides, generated):
        slide.thumbnail_path = jpg
    deck.thumbs_ready = bool(generated)
    logger.debug("Generated %d slide thumbnails from %s", len(generated), pdf_path.name)


def load_deck(
    path: str | Path,
    *,
    render_thumbnails: bool = True,
    async_thumbnails: bool = True,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> PresentationDeck:
    """Load slide count, titles, and optional thumbnails from a ``.pptx``, ``.odp``, or ``.pdf`` file."""
    deck_path = Path(path)
    if not deck_path.is_file():
        raise DeckError(f"Deck file not found: {deck_path}")

    suffix = deck_path.suffix.lower()
    if suffix == ".pptx":
        slides = _extract_pptx_slides(deck_path)
    elif suffix == ".odp":
        slides = _extract_odp_slides(deck_path)
    elif suffix == ".pdf":
        page_count = _count_pdf_pages(deck_path, which=which, run=run)
        slides = [SlideInfo(number=i) for i in range(1, page_count + 1)]
    else:
        raise DeckError(f"Unsupported deck format {suffix!r}; expected '.pptx', '.odp', or '.pdf'.")

    thumb_dir = tempfile.TemporaryDirectory(prefix="phone-slider-thumbs-") if render_thumbnails else None
    deck = PresentationDeck(
        source_path=deck_path,
        deck_type=suffix.lstrip("."),
        slides=slides,
        _thumb_dir=thumb_dir,
    )

    if render_thumbnails and which("pdftoppm"):
        def _bg_render() -> None:
            pdf_for_thumbs: Path | None = deck_path if suffix == ".pdf" else None
            if pdf_for_thumbs is None:
                soffice = which("libreoffice") or which("soffice")
                if soffice and deck._thumb_dir is not None:
                    try:
                        res = run(
                            [
                                soffice,
                                "--headless",
                                "--convert-to",
                                "pdf",
                                "--outdir",
                                deck._thumb_dir.name,
                                str(deck_path),
                            ],
                            stdin=subprocess.DEVNULL,
                            capture_output=True,
                            text=True,
                            timeout=45,
                            check=False,
                        )
                        if res.returncode == 0:
                            converted = Path(deck._thumb_dir.name) / f"{deck_path.stem}.pdf"
                            if converted.is_file():
                                pdf_for_thumbs = converted
                    except (OSError, subprocess.SubprocessError):
                        pdf_for_thumbs = None
            if pdf_for_thumbs is not None:
                _render_pdf_thumbnails(pdf_for_thumbs, deck, which=which, run=run)

        if async_thumbnails:
            threading.Thread(target=_bg_render, daemon=True).start()
        else:
            _bg_render()

    return deck


@dataclass
class PresentationState:
    """Thread-safe presentation slide counter and jump-to-slide controller."""

    total_slides: int = 20
    current_slide: int = 1
    jump_mode: str = "digits_enter"
    deck: PresentationDeck | None = None
    _locked_total: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        if self.jump_mode not in VALID_JUMP_MODES:
            raise DeckError(
                f"Invalid jump_mode {self.jump_mode!r}; expected one of {sorted(VALID_JUMP_MODES)}."
            )
        if self.deck is not None:
            self.total_slides = self.deck.total_slides
            self._locked_total = True
        self.total_slides = max(1, self.total_slides)
        self.current_slide = max(1, min(self.current_slide, self.total_slides))

    def apply_action(self, action_id: str) -> int:
        """Update tracked slide number in response to a remote button trigger."""
        with self._lock:
            if action_id == "next":
                if self.current_slide < self.total_slides:
                    self.current_slide += 1
                elif not self._locked_total:
                    self.current_slide += 1
                    self.total_slides = self.current_slide
            elif action_id == "prev":
                if self.current_slide > 1:
                    self.current_slide -= 1
            elif action_id in ("start", "home", "first"):
                self.current_slide = 1
            elif action_id in ("end", "last"):
                self.current_slide = self.total_slides
            return self.current_slide

    def sync_from_window(self, window: WindowInfo) -> None:
        """Incorporate slide/page numbers parsed from the active window title if present."""
        if window.parsed_slide is None:
            return
        with self._lock:
            if window.parsed_total is not None and not self._locked_total:
                self.total_slides = max(1, window.parsed_total)
            self.current_slide = max(1, min(window.parsed_slide, max(self.total_slides, window.parsed_slide)))

    def update_bounds(self, *, current_slide: int | None = None, total_slides: int | None = None) -> None:
        """Allow manual slide count / current slide resync from the remote UI."""
        with self._lock:
            if total_slides is not None and total_slides >= 1:
                self.total_slides = min(total_slides, 9999)
                self._locked_total = True
            if current_slide is not None and current_slide >= 1:
                self.current_slide = min(current_slide, self.total_slides)

    def set_jump_mode(self, jump_mode: str) -> None:
        if jump_mode not in VALID_JUMP_MODES:
            raise DeckError(f"Invalid jump_mode: {jump_mode!r}")
        with self._lock:
            self.jump_mode = jump_mode

    def jump_to_slide(self, target: int, backend: InputBackend) -> int:
        """Inject keystrokes to jump directly to slide *target* and update tracked state."""
        if target < 1 or target > 9999:
            raise DeckError(f"Slide number out of range (1..9999): {target}")

        with self._lock:
            mode = self.jump_mode
            current = self.current_slide

        if mode == "digits_enter":
            for digit in str(target):
                backend.press_keys([digit])
            backend.press_keys(["enter"])
        else:
            delta = target - current
            if abs(delta) > 200:
                raise DeckError(
                    f"Relative jump of {abs(delta)} slides exceeds 200-step limit; switch to 'digits_enter'."
                )
            key = "right" if delta > 0 else "left"
            for _ in range(abs(delta)):
                backend.press_keys([key])

        with self._lock:
            if target > self.total_slides and not self._locked_total:
                self.total_slides = target
            self.current_slide = target
            return self.current_slide

    def to_public_dict(self, *, window: WindowInfo | None = None) -> dict[str, Any]:
        with self._lock:
            if self.deck is not None:
                slides = [s.to_public_dict() for s in self.deck.slides]
                deck_name = self.deck.source_path.name
                thumbs_ready = self.deck.thumbs_ready
            else:
                slides = [
                    {"number": i, "title": f"Slide {i}", "has_thumbnail": False}
                    for i in range(1, self.total_slides + 1)
                ]
                deck_name = None
                thumbs_ready = False

            return {
                "current_slide": self.current_slide,
                "total_slides": self.total_slides,
                "jump_mode": self.jump_mode,
                "deck_name": deck_name,
                "thumbs_ready": thumbs_ready,
                "slides": slides,
                "window": window.to_public_dict() if window is not None else WindowInfo().to_public_dict(),
            }
