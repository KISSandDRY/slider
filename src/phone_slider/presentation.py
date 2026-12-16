"""Slide deck introspection (.pptx/.odp/.pdf), app auto-discovery, thumbnails, and slide state."""

from __future__ import annotations

from collections.abc import Callable
import concurrent.futures
from dataclasses import dataclass, field
import itertools
import logging
import os
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

from .backends.base import InputBackend
from .config import VALID_JUMP_MODES
from .preview import (
    compute_capture_signatures,
    compute_signatures_from_image,
    ncc_similarity,
)
from .window_info import WindowInfo

logger = logging.getLogger(__name__)

_PPTX_SLIDE_RE = re.compile(r"^ppt/slides/slide(\d+)\.xml$")
_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page\b(?!s)")
_PDF_TITLE_RE = re.compile(rb"/Title\s*\(((?:\\.|[^()\\]){1,240})\)")
_PDFINFO_PAGES_RE = re.compile(r"^Pages:\s+(\d+)", re.MULTILINE)
_PDFINFO_TITLE_RE = re.compile(r"^Title:\s*(.+)$", re.MULTILINE)
_DECK_EXTENSIONS = (".pptx", ".odp", ".pdf")
_PRESENTATION_APP_ICONS = frozenset({"powerpoint", "impress", "onlyoffice", "keynote", "pdf", "slides"})
_DECK_FILENAME_RE = re.compile(r"([\w .()-]+\.(?:pptx|odp|pdf))", re.IGNORECASE)
_BROWSER_TITLE_SUFFIX_RE = re.compile(
    r"\s+(?:—|-|\|)\s+(?:Mozilla Firefox|Firefox|Google Chrome|Chromium|Brave|Microsoft Edge|Edge|Vivaldi|Opera|Safari|LibreWolf|Floorp|Zen Browser)\b.*$",
    re.IGNORECASE,
)
_GENERIC_BROWSER_TITLES = frozenset(
    {"new tab", "mozilla firefox", "google chrome", "chromium", "settings", "extensions", "downloads"}
)
_XBEL_HREF_RE = re.compile(r'<bookmark\b[^>]*\bhref="(file://[^"]+)"', re.IGNORECASE)
_BROWSER_PRESENTATION_RE = re.compile(
    r"\b(?:google\s+slides|powerpoint|libreoffice\s+impress|onlyoffice|canva|prezi|pitch|reveal\.js|speaker\s*deck)\b"
    r"|\bslides?\s+\d+\s*(?:of|/)\s*\d+\b",
    re.IGNORECASE,
)

_WINDOWS_POWERPOINT_PROBE_PS = """
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ppt = [Runtime.InteropServices.Marshal]::GetActiveObject('PowerPoint.Application')
if ($ppt) {
  $pres = $ppt.ActivePresentation
  if ($pres) {
    $total = [int]$pres.Slides.Count
    $cur = 1
    if ($ppt.SlideShowWindows.Count -gt 0) {
      $cur = [int]$ppt.SlideShowWindows.Item(1).View.CurrentShowPosition
    } elseif ($ppt.ActiveWindow -and $ppt.ActiveWindow.View -and $ppt.ActiveWindow.View.Slide) {
      $cur = [int]$ppt.ActiveWindow.View.Slide.SlideIndex
    }
    if ($total -ge 1 -and $cur -gt $total) { $cur = $total }
    elseif ($cur -lt 1) { $cur = 1 }
    Write-Output ("CUR=" + $cur)
    Write-Output ("TOTAL=" + $total)
    Write-Output ("PATH=" + $pres.FullName)
  }
}
""".strip()


_DECK_ID_LOCK = threading.Lock()
_DECK_ID_COUNTER = itertools.count(1)


def _next_deck_id() -> int:
    with _DECK_ID_LOCK:
        return next(_DECK_ID_COUNTER)


def _deck_mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


class DeckError(ValueError):
    """Raised when a presentation deck file cannot be read or parsed."""


@dataclass(slots=True)
class SlideInfo:
    """Metadata for a single slide/page in the overview grid."""

    number: int
    title: str = ""
    thumbnail_path: Path | None = None
    notes: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "title": self.title or f"Slide {self.number}",
            "has_thumbnail": self.thumbnail_path is not None and self.thumbnail_path.is_file(),
            "notes": self.notes,
        }


@dataclass
class PresentationDeck:
    """Loaded deck metadata plus optional temporary rendered slide thumbnails."""

    source_path: Path
    deck_type: str
    slides: list[SlideInfo]
    deck_title: str = ""
    _thumb_dir: tempfile.TemporaryDirectory[str] | None = None
    thumbs_ready: bool = False
    thumbs_loading: bool = False
    on_thumbs_ready: Callable[[], None] | None = None
    deck_id: int = field(default_factory=_next_deck_id)
    _signatures: list[tuple[tuple[float, ...], tuple[float, ...]] | None] = field(default_factory=list)
    _closed: threading.Event = field(default_factory=threading.Event)
    _sig_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    @property
    def total_slides(self) -> int:
        return len(self.slides)

    def _compute_slide_sig(self, slide_num: int) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
        if self._closed.is_set():
            return None
        raw = self.get_thumbnail_bytes(slide_num)
        if raw is None:
            return None
        ctype = "image/bmp" if raw.startswith(b"BM") else "image/jpeg"
        return compute_signatures_from_image(raw, ctype)

    def get_signatures(self) -> list[tuple[tuple[float, ...], tuple[float, ...]] | None]:
        """Return cached normalized ``(full, center)`` visual signatures aligned with ``slides``."""
        if self._closed.is_set():
            return []
        with self._sig_lock:
            if self._closed.is_set():
                return []
            if len(self._signatures) == len(self.slides):
                return self._signatures
            indices = range(1, len(self.slides) + 1)
            if len(self.slides) >= 4:
                workers = min(4, max(1, os.cpu_count() or 2), len(self.slides))
                with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                    sigs = list(pool.map(self._compute_slide_sig, indices))
            else:
                sigs = [self._compute_slide_sig(idx) for idx in indices]
            if self._closed.is_set():
                return []
            self._signatures = sigs
            return self._signatures

    def get_thumbnail_bytes(self, slide_number: int) -> bytes | None:
        if self._closed.is_set() or not (1 <= slide_number <= len(self.slides)):
            return None
        path = self.slides[slide_number - 1].thumbnail_path
        if path is None or not path.is_file():
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None

    def close(self) -> None:
        self._closed.set()
        if self._thumb_dir is not None:
            self._thumb_dir.cleanup()
            self._thumb_dir = None


_MAX_XML_MEMBER_BYTES = 16 * 1024 * 1024
_MAX_NOTES_CHARS = 4000
_IGNORED_NOTE_PH_TYPES = frozenset({"sldNum", "ftr", "hdr", "dt"})
_IGNORED_ODP_NOTE_CLASSES = frozenset({"page-number", "footer", "header", "date-time"})


def _read_zip_xml_limited(zf: zipfile.ZipFile, member: str, path: Path) -> bytes:
    info = zf.getinfo(member)
    if info.file_size > _MAX_XML_MEMBER_BYTES:
        raise DeckError(f"Deck XML entry {member!r} in {path} exceeds size limit.")
    return zf.read(member)


def _trim_notes(lines: list[str]) -> str:
    joined = "\n".join(line for line in lines if line).strip()
    if len(joined) > _MAX_NOTES_CHARS:
        return joined[: _MAX_NOTES_CHARS - 1].rstrip() + "…"
    return joined


def _extract_pptx_notes_text(xml_bytes: bytes) -> str:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return ""
    lines: list[str] = []
    shapes = [el for el in root.iter() if el.tag.endswith("}sp") or el.tag == "sp"]
    containers = shapes if shapes else [root]
    for shape in containers:
        skip_shape = False
        for elem in shape.iter():
            if elem.tag.endswith("}ph") or elem.tag == "ph":
                ph_type = elem.attrib.get("type", "")
                if ph_type in _IGNORED_NOTE_PH_TYPES:
                    skip_shape = True
                    break
        if skip_shape:
            continue
        for para in shape.iter():
            if para.tag.endswith("}p") or para.tag == "p":
                runs = [t.text for t in para.iter() if (t.tag.endswith("}t") or t.tag == "t") and t.text]
                line = "".join(runs).strip()
                if line:
                    lines.append(line)
    return _trim_notes(lines)


def _extract_pptx_slide_notes(
    zf: zipfile.ZipFile,
    slide_member: str,
    path: Path,
    available: set[str],
) -> str:
    rels_member = f"{posixpath.dirname(slide_member)}/_rels/{posixpath.basename(slide_member)}.rels"
    if rels_member not in available:
        return ""
    try:
        rels_root = ET.fromstring(_read_zip_xml_limited(zf, rels_member, path))
    except (DeckError, ET.ParseError):
        return ""
    for rel in rels_root.iter():
        if not (rel.tag.endswith("}Relationship") or rel.tag == "Relationship"):
            continue
        rel_type = rel.attrib.get("Type", "")
        target = rel.attrib.get("Target", "")
        if not target or not rel_type.endswith("/notesSlide"):
            continue
        resolved = (
            target.lstrip("/")
            if target.startswith("/")
            else posixpath.normpath(posixpath.join(posixpath.dirname(slide_member), target))
        )
        if resolved.startswith("..") or resolved not in available:
            continue
        try:
            notes_bytes = _read_zip_xml_limited(zf, resolved, path)
        except DeckError:
            return ""
        return _extract_pptx_notes_text(notes_bytes)
    return ""


def _odp_paragraph_text(elem: ET.Element) -> str:
    parts: list[str] = []
    if elem.tag.endswith("}page-number"):
        return ""
    if elem.tag.endswith("}line-break"):
        parts.append("\n")
    elif elem.text:
        parts.append(elem.text)
    for child in elem:
        parts.append(_odp_paragraph_text(child))
        if child.tail:
            parts.append(child.tail)
    return "".join(parts)


def _extract_odp_slide_notes(page: ET.Element) -> str:
    lines: list[str] = []
    for notes_el in page.iter():
        if not notes_el.tag.endswith("}notes"):
            continue
        frames = [el for el in notes_el.iter() if el.tag.endswith("}frame")]
        containers = frames if frames else [notes_el]
        for container in containers:
            pres_class = next(
                (v for k, v in container.attrib.items() if k.endswith("}class")),
                "",
            )
            if pres_class in _IGNORED_ODP_NOTE_CLASSES:
                continue
            for child in container.iter():
                if child.tag.endswith("}p") or child.tag.endswith("}h"):
                    text = _odp_paragraph_text(child).strip()
                    if text:
                        lines.append(text)
    return _trim_notes(lines)


def _extract_odp_page_title(page: ET.Element) -> str:
    for attr_key, attr_val in page.attrib.items():
        if attr_key.endswith("}name") and attr_val.strip():
            return attr_val.strip()

    def _walk(node: ET.Element) -> str:
        if node.tag.endswith("}notes"):
            return ""
        if node.tag.endswith("}p") and node.text and node.text.strip():
            return node.text.strip()[:80]
        for child in node:
            found = _walk(child)
            if found:
                return found
        return ""

    return _walk(page)


def _extract_pptx_slides(path: Path) -> list[SlideInfo]:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            available = set(names)
            numbered: list[tuple[int, str]] = []
            for name in names:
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
                    xml_bytes = _read_zip_xml_limited(zf, member, path)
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
                notes = _extract_pptx_slide_notes(zf, member, path, available)
                slides.append(SlideInfo(number=idx, title=title, notes=notes))
            return slides
    except zipfile.BadZipFile as exc:
        raise DeckError(f"Invalid PPTX file {path}: {exc}") from exc


def _extract_odp_slides(path: Path) -> list[SlideInfo]:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "content.xml" not in zf.namelist():
                raise DeckError(f"Missing content.xml in ODP archive: {path}")
            root = ET.fromstring(_read_zip_xml_limited(zf, "content.xml", path))
    except (zipfile.BadZipFile, ET.ParseError) as exc:
        raise DeckError(f"Invalid ODP file {path}: {exc}") from exc

    pages = [elem for elem in root.iter() if elem.tag.endswith("}page")]
    if not pages:
        raise DeckError(f"No <draw:page> slides found in ODP file: {path}")

    slides: list[SlideInfo] = []
    for idx, page in enumerate(pages, start=1):
        title = _extract_odp_page_title(page)
        notes = _extract_odp_slide_notes(page)
        slides.append(SlideInfo(number=idx, title=title, notes=notes))
    return slides


def _decode_pdf_literal_bytes(raw_val: bytes) -> str:
    """Decode a PDF literal string (supports basic backslash escapes & UTF-16BE BOM)."""
    unescaped = bytearray()
    i = 0
    n = len(raw_val)
    while i < n:
        ch = raw_val[i]
        if ch == 0x5C and i + 1 < n:  # backslash escape
            nxt = raw_val[i + 1]
            escape_map = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}
            if nxt in escape_map:
                unescaped.append(escape_map[nxt])
                i += 2
                continue
            if nxt in (ord("("), ord(")"), 0x5C):
                unescaped.append(nxt)
                i += 2
                continue
        unescaped.append(ch)
        i += 1
    data = bytes(unescaped)
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be", errors="ignore").strip()
    return (
        data.decode("utf-8", errors="ignore").strip() or data.decode("latin-1", errors="ignore").strip()
    )


def _extract_pdf_title_from_bytes(raw: bytes) -> str:
    """Extract PDF ``/Title`` metadata cleanly without external subprocesses."""
    match = _PDF_TITLE_RE.search(raw)
    if not match:
        return ""
    title = _decode_pdf_literal_bytes(match.group(1))
    return title[:160].strip() if len(title) >= 2 else ""


def _extract_pdf_title_fast(path: Path) -> str:
    """Read head/tail slices of a PDF to inspect its ``/Title`` metadata."""
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            head = handle.read(32768)
            tail = b""
            if size > 32768:
                handle.seek(max(0, size - 32768))
                tail = handle.read(32768)
    except OSError:
        return ""
    return _extract_pdf_title_from_bytes(head) or _extract_pdf_title_from_bytes(tail)


def _strip_browser_suffix(window_title: str) -> str:
    """Return a clean tab title from Firefox/Chrome/Chromium/Edge window titles."""
    cleaned = _BROWSER_TITLE_SUFFIX_RE.sub("", (window_title or "").strip()).strip()
    return cleaned


def _title_matches_candidate(tab_lower: str, candidate: str) -> bool:
    """Match a tab title against a deck stem or PDF Document Title cleanly."""
    cand_lower = candidate.strip().lower()
    if not cand_lower or cand_lower in _GENERIC_BROWSER_TITLES:
        return False
    if cand_lower == tab_lower:
        return True
    if len(cand_lower) >= 6:
        pattern = re.compile(rf"(?<!\w){re.escape(cand_lower)}(?!\w)")
        if pattern.search(tab_lower):
            return True
    return False


def _read_pdf_metadata_and_pages(
    path: Path,
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[int, str]:
    pdf_title = ""
    pdfinfo = which("pdfinfo")
    if pdfinfo:
        try:
            res = run(
                [pdfinfo, str(path)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=5,
                check=False,
            )
            if res.returncode == 0:
                title_m = _PDFINFO_TITLE_RE.search(res.stdout)
                if title_m:
                    pdf_title = title_m.group(1).strip()[:160]
                match = _PDFINFO_PAGES_RE.search(res.stdout)
                if match:
                    if not pdf_title:
                        pdf_title = _extract_pdf_title_fast(path)
                    return max(1, int(match.group(1))), pdf_title
        except (OSError, subprocess.SubprocessError):
            pass

    raw = path.read_bytes()
    count = len(_PDF_PAGE_RE.findall(raw))
    if count <= 0:
        raise DeckError(f"Could not determine page count for PDF: {path}")
    if not pdf_title:
        pdf_title = _extract_pdf_title_from_bytes(raw[:32768]) or _extract_pdf_title_from_bytes(
            raw[-32768:]
        )
    return count, pdf_title


def _count_pdf_pages(
    path: Path,
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> int:
    count, _ = _read_pdf_metadata_and_pages(path, which=which, run=run)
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

    def _thumb_sort_key(path: Path) -> tuple[int, str]:
        suffix_num = path.stem.rsplit("-", 1)[-1]
        return (int(suffix_num) if suffix_num.isdigit() else 0, path.name)

    generated = sorted(Path(deck._thumb_dir.name).glob("slide-*.jpg"), key=_thumb_sort_key)
    for slide, jpg in zip(deck.slides, generated, strict=False):
        slide.thumbnail_path = jpg
    deck.thumbs_ready = bool(generated)
    logger.debug("Generated %d slide thumbnails from %s", len(generated), pdf_path.name)


def _find_soffice(
    which: Callable[[str], str | None],
    *,
    platform: str | None = None,
) -> str | None:
    """Locate LibreOffice headless binary on PATH or standard Windows install paths."""
    found = which("libreoffice") or which("soffice")
    if found:
        return found
    plat = platform if platform is not None else sys.platform
    if plat == "win32":
        for env_var in ("ProgramFiles", "ProgramFiles(x86)"):
            root = os.environ.get(env_var)
            if not root:
                continue
            for exe_name in ("soffice.com", "soffice.exe"):
                candidate = Path(root) / "LibreOffice" / "program" / exe_name
                if candidate.is_file():
                    return str(candidate)
    return None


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
    deck_title = ""
    if suffix == ".pptx":
        slides = _extract_pptx_slides(deck_path)
    elif suffix == ".odp":
        slides = _extract_odp_slides(deck_path)
    elif suffix == ".pdf":
        page_count, deck_title = _read_pdf_metadata_and_pages(deck_path, which=which, run=run)
        slides = [SlideInfo(number=i) for i in range(1, page_count + 1)]
    else:
        raise DeckError(f"Unsupported deck format {suffix!r}; expected '.pptx', '.odp', or '.pdf'.")

    thumb_dir = tempfile.TemporaryDirectory(prefix="phone-slider-thumbs-") if render_thumbnails else None
    deck = PresentationDeck(
        source_path=deck_path,
        deck_type=suffix.lstrip("."),
        slides=slides,
        deck_title=deck_title,
        _thumb_dir=thumb_dir,
    )

    if render_thumbnails and which("pdftoppm"):
        deck.thumbs_loading = True

        def _bg_render() -> None:
            try:
                if deck._closed.is_set():
                    return
                pdf_for_thumbs: Path | None = deck_path if suffix == ".pdf" else None
                if pdf_for_thumbs is None:
                    soffice = _find_soffice(which)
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
                                errors="replace",
                                timeout=45,
                                check=False,
                            )
                            if res.returncode == 0 and not deck._closed.is_set():
                                converted = Path(deck._thumb_dir.name) / f"{deck_path.stem}.pdf"
                                if converted.is_file():
                                    pdf_for_thumbs = converted
                                else:
                                    pdf_for_thumbs = next(Path(deck._thumb_dir.name).glob("*.pdf"), None)
                        except (OSError, subprocess.SubprocessError):
                            pdf_for_thumbs = None
                if pdf_for_thumbs is not None and not deck._closed.is_set():
                    _render_pdf_thumbnails(pdf_for_thumbs, deck, which=which, run=run)
                    if deck.thumbs_ready and not deck._closed.is_set():
                        deck.get_signatures()
            finally:
                deck.thumbs_loading = False
                if deck.on_thumbs_ready is not None and not deck._closed.is_set():
                    deck.on_thumbs_ready()

        if async_thumbnails:
            threading.Thread(target=_bg_render, daemon=True).start()
        else:
            _bg_render()

    return deck


def _collect_proc_deck_candidates(proc_dir: Path) -> list[Path]:
    seen: dict[Path, None] = {}

    def _add(p: Path) -> None:
        if p.name.lower().endswith(_DECK_EXTENSIONS) and "phone-slider-" not in str(p):
            try:
                if p.is_file():
                    seen.setdefault(p, None)
            except OSError:
                pass

    fd_dir = proc_dir / "fd"
    if fd_dir.is_dir():
        try:
            for fd_entry in fd_dir.iterdir():
                try:
                    target = os.readlink(fd_entry)
                except OSError:
                    continue
                target_path = Path(target)
                name = target_path.name
                if name.startswith(".~lock.") and name.endswith("#"):
                    real_name = name[len(".~lock.") : -1]
                    _add(target_path.parent / real_name)
                else:
                    _add(target_path)
        except OSError:
            pass

    cmdline_file = proc_dir / "cmdline"
    try:
        raw = cmdline_file.read_bytes()
        for arg in raw.decode("utf-8", errors="ignore").split("\x00"):
            if arg.lower().endswith(_DECK_EXTENSIONS):
                _add(Path(arg))
    except OSError:
        pass
    return list(seen.keys())


def _user_deck_folders(home_dir: Path | None = None) -> tuple[Path, ...]:
    home = home_dir if home_dir is not None else Path.home()
    return (
        home / "Downloads",
        home / "Documents",
        home / "Desktop",
    )


def _recent_xbel_decks(xbel_path: Path | None = None, *, limit: int = 30) -> list[Path]:
    """Read recently opened local deck files from XDG ``recently-used.xbel``."""
    target = (
        xbel_path if xbel_path is not None else (Path.home() / ".local" / "share" / "recently-used.xbel")
    )
    if not target.is_file():
        return []
    try:
        text = target.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    found: list[Path] = []
    seen: set[Path] = set()
    for raw_href in reversed(_XBEL_HREF_RE.findall(text)):
        parsed = urllib.parse.urlsplit(raw_href)
        local_str = urllib.request.url2pathname(parsed.path)
        if not local_str:
            continue
        local = Path(local_str)
        if not local.name.lower().endswith(_DECK_EXTENSIONS) or "phone-slider-" in str(local):
            continue
        if local in seen:
            continue
        try:
            if local.is_file():
                seen.add(local)
                found.append(local)
                if len(found) >= limit:
                    break
        except OSError:
            continue
    return found


def _collect_proc_tree_candidates(pid: int, proc_root: Path) -> list[Path]:
    """Collect open deck paths from *pid* and its direct/child renderer processes on Linux."""
    candidates: list[Path] = []
    seen: set[Path] = set()
    visited_pids: set[int] = set()
    queue = [pid]
    while queue and len(visited_pids) < 24:
        cur_pid = queue.pop(0)
        if cur_pid <= 0 or cur_pid in visited_pids:
            continue
        visited_pids.add(cur_pid)
        proc_dir = proc_root / str(cur_pid)
        if not proc_dir.is_dir():
            continue
        for item in _collect_proc_deck_candidates(proc_dir):
            if item not in seen:
                seen.add(item)
                candidates.append(item)
        task_dir = proc_dir / "task"
        if task_dir.is_dir():
            try:
                for tid_dir in task_dir.iterdir():
                    ch_file = tid_dir / "children"
                    if ch_file.is_file():
                        queue.extend(
                            int(raw_child)
                            for raw_child in ch_file.read_text(encoding="utf-8", errors="ignore").split()
                            if raw_child.isdigit()
                        )
            except OSError:
                continue
    return candidates


def find_open_deck_for_browser(
    window: WindowInfo,
    *,
    platform: str | None = None,
    proc_root: Path = Path("/proc"),
    search_dirs: tuple[Path, ...] = (),
    home_dir: Path | None = None,
    xbel_path: Path | None = None,
) -> Path | None:
    """Locate a local PDF/presentation opened in Firefox, Chrome, or Chromium."""
    title = window.title or ""
    if not title:
        return None
    plat = platform if platform is not None else sys.platform
    tab_title = _strip_browser_suffix(title)
    tab_lower = tab_title.lower()
    if not tab_lower or tab_lower in _GENERIC_BROWSER_TITLES:
        return None

    proc_cands: list[Path] = []
    if plat.startswith("linux") and window.pid:
        proc_cands = _collect_proc_tree_candidates(window.pid, proc_root)
    recent_cands = _recent_xbel_decks(xbel_path)
    extra_folders = [*search_dirs, Path.cwd(), *_user_deck_folders(home_dir)]

    named = _DECK_FILENAME_RE.search(title)
    if named:
        named_file = named.group(1)
        named_lower = named_file.lower()
        for cand in [*proc_cands, *recent_cands]:
            if cand.name.lower() == named_lower and cand.is_file():
                return cand
        checked: set[Path] = set()
        for folder in extra_folders:
            if folder in checked:
                continue
            checked.add(folder)
            probe_path = folder / named_file
            try:
                if probe_path.is_file():
                    return probe_path
            except OSError:
                continue

    # Match PDF /Title metadata or file stem for tabs whose PDF Title hides '.pdf' in the browser bar.
    recent_pool: list[Path] = []
    seen_pool: set[Path] = set()
    for p in [*proc_cands, *recent_cands]:
        if p not in seen_pool:
            seen_pool.add(p)
            recent_pool.append(p)

    folder_files: list[tuple[int, Path]] = []
    for folder in extra_folders:
        if not folder.is_dir():
            continue
        try:
            for entry in folder.iterdir():
                if not entry.name.lower().endswith(_DECK_EXTENSIONS) or entry in seen_pool:
                    continue
                try:
                    st = entry.stat()
                    if entry.is_file():
                        folder_files.append((st.st_mtime_ns, entry))
                except OSError:
                    continue
        except OSError:
            continue
    folder_files.sort(key=lambda item: item[0], reverse=True)
    for _mt, entry in folder_files[:30]:
        recent_pool.append(entry)

    for cand in recent_pool[:35]:
        if _title_matches_candidate(tab_lower, cand.stem):
            return cand
        if cand.suffix.lower() == ".pdf":
            pdf_title = _extract_pdf_title_fast(cand)
            if pdf_title and _title_matches_candidate(tab_lower, pdf_title):
                return cand
    return None


def find_open_deck_in_linux_proc(
    pid: int,
    *,
    proc_root: Path = Path("/proc"),
    preferred_title: str = "",
    search_dirs: tuple[Path, ...] = (),
    home_dir: Path | None = None,
) -> Path | None:
    """Inspect a Linux process tree's fds/cmdline for an open deck matching *preferred_title*."""
    if pid <= 0:
        return None
    proc_dir = proc_root / str(pid)
    if not proc_dir.is_dir():
        return None

    candidates = _collect_proc_tree_candidates(pid, proc_root)
    if preferred_title:
        title_lower = preferred_title.lower()
        scored: list[tuple[int, int, Path]] = []
        for cand in candidates:
            name_lower = cand.name.lower()
            stem_lower = cand.stem.lower()
            if name_lower and name_lower in title_lower:
                scored.append((2, len(name_lower), cand))
            elif stem_lower and len(stem_lower) >= 2 and stem_lower in title_lower:
                scored.append((1, len(stem_lower), cand))
        if scored:
            scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
            return scored[0][2]

        named = _DECK_FILENAME_RE.search(preferred_title)
        if named:
            named_file = named.group(1)
            extra_dirs = [
                *search_dirs,
                *(c.parent for c in candidates),
                Path.cwd(),
                *_user_deck_folders(home_dir),
            ]
            checked: set[Path] = set()
            for folder in extra_dirs:
                if folder in checked:
                    continue
                checked.add(folder)
                probe_path = folder / named_file
                if probe_path.is_file():
                    return probe_path
            # Window explicitly names a different deck file than the open candidates.
            return None

    return candidates[0] if candidates else None


@dataclass(frozen=True, slots=True)
class AppSlideProbe:
    """Live slide telemetry discovered directly from a running presentation app."""

    current_slide: int | None = None
    total_slides: int | None = None
    deck_path: Path | None = None


def probe_windows_powerpoint(
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> AppSlideProbe | None:
    """Query Microsoft PowerPoint COM automation via PowerShell on Windows."""
    ps = which("powershell.exe") or which("powershell")
    if not ps:
        return None
    try:
        res = run(
            [ps, "-NoProfile", "-Command", _WINDOWS_POWERPOINT_PROBE_PS],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0 or not res.stdout.strip():
        return None

    parsed: dict[str, str] = {}
    for line in res.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            parsed[k.strip()] = v.strip()

    cur = int(parsed["CUR"]) if parsed.get("CUR", "").isdigit() else None
    tot = int(parsed["TOTAL"]) if parsed.get("TOTAL", "").isdigit() else None
    raw_path = parsed.get("PATH", "")
    deck_path = (
        Path(raw_path)
        if raw_path and not raw_path.startswith(("http://", "https://")) and Path(raw_path).is_file()
        else None
    )
    if cur is None and tot is None and deck_path is None:
        return None
    return AppSlideProbe(current_slide=cur, total_slides=tot, deck_path=deck_path)


@dataclass
class PresentationState:
    """Thread-safe presentation slide counter, app auto-discovery, and jump controller."""

    total_slides: int | None = None
    current_slide: int = 1
    jump_mode: str = "digits_enter"
    jump_mode_auto: bool = False
    deck: PresentationDeck | None = None
    auto_discover: bool = True
    on_change: Callable[[], None] | None = None
    is_blacked: bool = False
    _locked_total: bool = False
    _needs_visual_sync: bool = False
    _auto_deck_path: Path | None = None
    _deck_cache: dict[Path, tuple[int, PresentationDeck]] = field(default_factory=dict)
    _last_probe_at: float = 0.0
    _last_probe_win_key: tuple[str, int | None] | None = None
    _pending_probe_window: WindowInfo | None = None
    _pending_probe_plat: str = ""
    _unmatched_win_key: tuple[str, str] | None = None
    _probing: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        if self.jump_mode not in VALID_JUMP_MODES:
            raise DeckError(
                f"Invalid jump_mode {self.jump_mode!r}; expected one of {sorted(VALID_JUMP_MODES)}."
            )
        if self.deck is not None:
            self.total_slides = self.deck.total_slides
            self._locked_total = True
            self.deck.on_thumbs_ready = self._notify_thumbs_ready
            if self.jump_mode_auto and self.deck.deck_type == "pdf":
                self.jump_mode = "relative_steps"
        elif self.total_slides is not None:
            self.total_slides = max(1, min(self.total_slides, 9999))
            self._locked_total = True

        self.current_slide = max(1, self.current_slide)
        if self.total_slides is not None:
            self.current_slide = min(self.current_slide, self.total_slides)

    def _notify_thumbs_ready(self) -> None:
        if self.on_change is not None:
            self.on_change()

    def apply_action(self, action_id: str) -> int:
        """Update tracked slide number in response to a remote button trigger."""
        with self._lock:
            if action_id == "next":
                if self.total_slides is None or self.current_slide < self.total_slides:
                    self.current_slide += 1
            elif action_id == "prev":
                if self.current_slide > 1:
                    self.current_slide -= 1
            elif action_id in ("start", "home", "first"):
                self.current_slide = 1
            elif action_id in ("end", "last") and self.total_slides is not None:
                self.current_slide = self.total_slides
            elif action_id == "blank":
                self.is_blacked = not self.is_blacked
            elif action_id == "exit":
                self.is_blacked = False
            return self.current_slide

    def _sync_auto_jump_mode(self, window: WindowInfo | None) -> None:
        if not self.jump_mode_auto or window is None:
            return
        deck_is_pdf = (
            self.deck is not None
            and self.deck.deck_type == "pdf"
            and self._window_matches_deck_context(self.deck, self._auto_deck_path, window)
        )
        if window.icon_key == "pdf" or deck_is_pdf:
            self.jump_mode = "relative_steps"
        elif window.icon_key in ("powerpoint", "impress", "onlyoffice", "keynote", "slides"):
            self.jump_mode = "digits_enter"

    def sync_from_window(
        self,
        window: WindowInfo,
        *,
        platform: str | None = None,
    ) -> None:
        """Incorporate title slide numbers and trigger non-blocking app/deck discovery."""
        is_browser_candidate = window.icon_key == "browser" and bool(_strip_browser_suffix(window.title))
        is_presenting = self.is_active_presentation(window)
        if not is_presenting and not is_browser_candidate:
            return
        plat = platform if platform is not None else sys.platform
        win_key = (window.title, window.pid)
        with self._lock:
            self._sync_auto_jump_mode(window)
            deck_matches = self.deck is not None and self._window_matches_deck_context(
                self.deck, self._auto_deck_path, window
            )
            if is_presenting:
                if window.parsed_slide is not None:
                    if window.parsed_total is not None and (not self._locked_total or not deck_matches):
                        self.total_slides = max(1, window.parsed_total)
                    max_bound = self.total_slides or window.parsed_slide
                    self.current_slide = max(
                        1, min(window.parsed_slide, max(max_bound, window.parsed_slide))
                    )
                    self._needs_visual_sync = False
                    self._unmatched_win_key = None
                elif not deck_matches and (self.deck is not None or self._unmatched_win_key is not None):
                    unmatched_key = (window.title, window.app_id)
                    if unmatched_key != self._unmatched_win_key:
                        self._unmatched_win_key = unmatched_key
                        self.current_slide = 1
                        if not self._locked_total:
                            self.total_slides = window.parsed_total
                        self._needs_visual_sync = False
                elif deck_matches:
                    self._unmatched_win_key = None

            is_win_ppt = plat == "win32" and window.icon_key == "powerpoint"
            if not self.auto_discover or (
                self._locked_total
                and self.deck is not None
                and self._auto_deck_path is None
                and not is_win_ppt
            ):
                return

            now = time.monotonic()
            window_switched = win_key != self._last_probe_win_key or (is_presenting and not deck_matches)
            if self._probing:
                if win_key != self._last_probe_win_key:
                    self._pending_probe_window = window
                    self._pending_probe_plat = plat
                return
            if not window_switched and (now - self._last_probe_at) < 0.8:
                return
            if is_browser_candidate and not is_presenting and not window_switched:
                return
            self._probing = True
            self._last_probe_at = now
            self._last_probe_win_key = win_key
            self._pending_probe_window = None

        threading.Thread(
            target=self._discover_async,
            args=(window, plat),
            daemon=True,
        ).start()

    def _discover_async(self, window: WindowInfo, plat: str) -> None:
        next_req: tuple[WindowInfo, str] | None = None
        try:
            probe: AppSlideProbe | None = None
            with self._lock:
                search_dirs = tuple(
                    dict.fromkeys(
                        [
                            *(p.parent for p in self._deck_cache),
                            *([self._auto_deck_path.parent] if self._auto_deck_path else []),
                        ]
                    )
                )
            if plat == "win32" and window.icon_key == "powerpoint":
                probe = probe_windows_powerpoint()
            elif window.icon_key in ("pdf", "browser"):
                found = find_open_deck_for_browser(
                    window,
                    platform=plat,
                    search_dirs=search_dirs,
                )
                if found is not None:
                    probe = AppSlideProbe(deck_path=found)
            elif plat.startswith("linux") and window.pid:
                found = find_open_deck_in_linux_proc(
                    window.pid,
                    preferred_title=window.title,
                    search_dirs=search_dirs,
                )
                if found is not None:
                    probe = AppSlideProbe(deck_path=found)

            if probe is not None:
                self._apply_probe(probe)
        finally:
            with self._lock:
                self._probing = False
                if self._pending_probe_window is not None:
                    pw = self._pending_probe_window
                    pp = self._pending_probe_plat or plat
                    self._pending_probe_window = None
                    self._pending_probe_plat = ""
                    self._probing = True
                    self._last_probe_at = time.monotonic()
                    self._last_probe_win_key = (pw.title, pw.pid)
                    next_req = (pw, pp)
        if next_req is not None:
            threading.Thread(
                target=self._discover_async,
                args=next_req,
                daemon=True,
            ).start()

    def _apply_probe(self, probe: AppSlideProbe) -> None:
        new_deck: PresentationDeck | None = None
        evicted_deck: PresentationDeck | None = None
        swapped_from_cache = False

        with self._lock:
            prev_state = (self.current_slide, self.total_slides, self._auto_deck_path)
            deck_changed = probe.deck_path is not None and probe.deck_path != self._auto_deck_path
            need_deck = (
                probe.deck_path is not None
                and deck_changed
                and (self.deck is None or self._auto_deck_path is not None)
            )
            if probe.total_slides is not None and (
                not self._locked_total or self._auto_deck_path is not None
            ):
                self.total_slides = max(1, probe.total_slides)
            if probe.current_slide is not None and probe.current_slide >= 1:
                self.current_slide = probe.current_slide
                self._needs_visual_sync = False
            elif need_deck:
                self.current_slide = 1
                self._needs_visual_sync = True

        if need_deck and probe.deck_path is not None:
            mtime = _deck_mtime_ns(probe.deck_path)
            with self._lock:
                cached = self._deck_cache.get(probe.deck_path)
                if cached is not None and cached[0] == mtime and not cached[1]._closed.is_set():
                    new_deck = cached[1]
                    swapped_from_cache = True
            if new_deck is None:
                try:
                    new_deck = load_deck(probe.deck_path)
                except DeckError:
                    new_deck = None

        if new_deck is not None and probe.deck_path is not None:
            mtime = _deck_mtime_ns(probe.deck_path)
            with self._lock:
                if self.deck is None or self._auto_deck_path is not None:
                    old_entry = self._deck_cache.get(probe.deck_path)
                    if old_entry is not None and old_entry[1] is not new_deck:
                        evicted_deck = old_entry[1]
                    self._deck_cache.pop(probe.deck_path, None)
                    self._deck_cache[probe.deck_path] = (mtime, new_deck)
                    while len(self._deck_cache) > 4:
                        oldest_path, (_mt, oldest_deck) = next(iter(self._deck_cache.items()))
                        if oldest_deck is self.deck or oldest_deck is new_deck:
                            break
                        self._deck_cache.pop(oldest_path)
                        evicted_deck = evicted_deck or oldest_deck
                    new_deck.on_thumbs_ready = self._notify_thumbs_ready
                    self.deck = new_deck
                    self._auto_deck_path = probe.deck_path
                    self.total_slides = new_deck.total_slides
                    if probe.current_slide is not None and probe.current_slide >= 1:
                        self.current_slide = max(1, min(probe.current_slide, self.total_slides))
                        self._needs_visual_sync = False
                    else:
                        self.current_slide = 1
                        self._needs_visual_sync = True
                    self._unmatched_win_key = None
                    new_deck = None
            if evicted_deck is not None and evicted_deck is not self.deck:
                evicted_deck.close()
        if new_deck is not None and not swapped_from_cache:
            new_deck.close()

        with self._lock:
            changed = (self.current_slide, self.total_slides, self._auto_deck_path) != prev_state
        if changed and self.on_change is not None:
            self.on_change()

    def update_bounds(
        self, *, current_slide: int | None = None, total_slides: int | None = None
    ) -> None:
        """Allow manual slide count / current slide resync from the remote UI."""
        with self._lock:
            if total_slides is not None and total_slides >= 1:
                self.total_slides = min(total_slides, 9999)
                self._locked_total = True
            if current_slide is not None and current_slide >= 1:
                self.current_slide = (
                    min(current_slide, self.total_slides) if self.total_slides else current_slide
                )
                self._needs_visual_sync = False

    def set_jump_mode(self, jump_mode: str, *, lock: bool = True) -> None:
        if jump_mode not in VALID_JUMP_MODES:
            raise DeckError(f"Invalid jump_mode: {jump_mode!r}")
        with self._lock:
            self.jump_mode = jump_mode
            if lock:
                self.jump_mode_auto = False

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
            if self.total_slides is not None and target > self.total_slides and not self._locked_total:
                self.total_slides = target
            self.current_slide = target
            if mode == "digits_enter":
                self._needs_visual_sync = False
            return self.current_slide

    def close(self) -> None:
        with self._lock:
            deck = self.deck
            self.deck = None
            cached_decks = [d for _mt, d in self._deck_cache.values()]
            self._deck_cache.clear()
        seen_ids: set[int] = set()
        for item in [deck, *cached_decks]:
            if item is not None and id(item) not in seen_ids:
                seen_ids.add(id(item))
                item.close()

    def window_matches_loaded_deck(self, window: WindowInfo | None) -> bool:
        """Return True if *self.deck* corresponds to the currently focused presentation window."""
        with self._lock:
            deck = self.deck
            auto_path = self._auto_deck_path
        if deck is None:
            return False
        return self._window_matches_deck_context(deck, auto_path, window)

    @staticmethod
    def _window_matches_deck_context(
        deck: PresentationDeck,
        auto_path: Path | None,
        window: WindowInfo | None,
    ) -> bool:
        if window is None:
            return True
        title_lower = (window.title or "").lower()
        stem_lower = deck.source_path.stem.lower()
        named = _DECK_FILENAME_RE.search(window.title or "")
        if named:
            found_stem = Path(named.group(1)).stem.lower()
            if found_stem != stem_lower and stem_lower not in title_lower:
                return False
        tab_lower = _strip_browser_suffix(window.title or "").lower()
        if deck.deck_title and tab_lower and _title_matches_candidate(tab_lower, deck.deck_title):
            return True
        if window.icon_key in _PRESENTATION_APP_ICONS:
            return True
        if window.icon_key == "browser":
            return stem_lower in title_lower or deck.source_path.name.lower() in title_lower
        return bool(
            window.source == "unavailable"
            and not window.title
            and not window.app_id
            and auto_path is None
        )

    def is_active_presentation(self, window: WindowInfo | None) -> bool:
        """Return True only when a genuine presentation app or deck tab is in focus."""
        if window is None:
            return False
        if window.icon_key in _PRESENTATION_APP_ICONS:
            return True
        if window.icon_key in ("browser", "window"):
            if window.parsed_slide is not None:
                return True
            title = window.title or ""
            if _DECK_FILENAME_RE.search(title) or _BROWSER_PRESENTATION_RE.search(title):
                return True
            with self._lock:
                deck = self.deck
            if deck is not None:
                title_lower = title.lower()
                tab_lower = _strip_browser_suffix(title).lower()
                if (
                    deck.deck_title
                    and tab_lower
                    and _title_matches_candidate(tab_lower, deck.deck_title)
                ):
                    return True
                return (
                    deck.source_path.stem.lower() in title_lower
                    or deck.source_path.name.lower() in title_lower
                )
        return False

    def matches_active_window(self, window: WindowInfo | None) -> bool:
        """Return True when the focused desktop window still matches our rendered deck slides."""
        if not self.is_active_presentation(window):
            return False
        with self._lock:
            deck = self.deck
            cur = self.current_slide
            auto_path = self._auto_deck_path
        if deck is None or not deck.thumbs_ready or deck.get_thumbnail_bytes(cur) is None:
            return False
        return self._window_matches_deck_context(deck, auto_path, window)

    def should_track_action(self, window: WindowInfo | None) -> bool:
        """Return True only when a genuine presentation (matching loaded deck, if any) is focused."""
        if not self.is_active_presentation(window):
            return False
        with self._lock:
            deck = self.deck
            auto_path = self._auto_deck_path
        if deck is not None:
            return self._window_matches_deck_context(deck, auto_path, window)
        return True

    @property
    def needs_visual_sync(self) -> bool:
        with self._lock:
            return self._needs_visual_sync

    def mark_visual_sync_needed(self) -> None:
        with self._lock:
            self._needs_visual_sync = True

    @staticmethod
    def _score_slide_pair(
        cap: Any,
        slide_pair: tuple[tuple[float, ...], tuple[float, ...]],
    ) -> float:
        slide_full, slide_center = slide_pair
        return max(
            ncc_similarity(cap.full, slide_full),
            ncc_similarity(cap.center, slide_center),
            ncc_similarity(cap.edit_wide, slide_full),
            ncc_similarity(cap.edit_sidebar, slide_full),
            ncc_similarity(cap.presenter_left, slide_full),
        )

    def looks_like_current_slide(self, data: bytes, content_type: str = "") -> bool:
        """Return True when *data* reasonably resembles ``current_slide`` (or deck sigs are absent)."""
        with self._lock:
            deck = self.deck
            cur = self.current_slide
        if deck is None or not deck.thumbs_ready:
            return True
        sigs = deck.get_signatures()
        if not (1 <= cur <= len(sigs)) or sigs[cur - 1] is None:
            return True
        cap = compute_capture_signatures(data, content_type)
        if cap is None:
            return True
        slide_pair = sigs[cur - 1]
        if slide_pair is None:
            return True
        return self._score_slide_pair(cap, slide_pair) >= 0.58

    def identify_slide_from_image(self, data: bytes, content_type: str = "") -> int | None:
        """Visually match a live window capture against deck thumbnails to restore current_slide."""
        with self._lock:
            deck = self.deck
        if deck is None or not deck.thumbs_ready:
            return None
        sigs = deck.get_signatures()
        cap = compute_capture_signatures(data, content_type)
        if cap is None:
            return None

        scores: list[tuple[float, int]] = []
        for idx, slide_pair in enumerate(sigs, start=1):
            if slide_pair is None:
                continue
            sim = self._score_slide_pair(cap, slide_pair)
            scores.append((sim, idx))
        if not scores:
            return None
        scores.sort(reverse=True)
        best_score, best_slide = scores[0]
        second_score = scores[1][0] if len(scores) > 1 else -1.0
        if best_score < 0.68:
            return None
        if len(scores) > 1 and (best_score - second_score) < 0.03 and best_score < 0.90:
            return None

        with self._lock:
            self.current_slide = best_slide
            self._needs_visual_sync = False
        logger.info(
            "Restored current slide to #%d via visual match (score=%.3f)", best_slide, best_score
        )
        return best_slide

    def to_public_dict(
        self,
        *,
        window: WindowInfo | None = None,
        preview_available: bool = False,
        always_preview: bool = False,
        prefer_live_preview: bool = False,
    ) -> dict[str, Any]:
        is_presenting = self.is_active_presentation(window)
        preview_source = (
            "deck"
            if (
                not always_preview
                and not prefer_live_preview
                and is_presenting
                and self.matches_active_window(window)
            )
            else "live"
        )
        with self._lock:
            self._sync_auto_jump_mode(window)
            deck_matches_win = self.deck is not None and self._window_matches_deck_context(
                self.deck, self._auto_deck_path, window
            )
            current_notes = ""
            if not is_presenting:
                slides: list[dict[str, Any]] = []
                deck_id = 0
                deck_name = None
                thumbs_ready = False
                thumbs_loading = False
                known_total = (
                    self.deck.total_slides
                    if (self.deck is not None and deck_matches_win)
                    else self.total_slides
                )
            elif self.deck is not None and deck_matches_win:
                slides = [s.to_public_dict() for s in self.deck.slides]
                deck_id = self.deck.deck_id
                deck_name = self.deck.source_path.name
                thumbs_ready = self.deck.thumbs_ready
                thumbs_loading = self.deck.thumbs_loading
                known_total = self.deck.total_slides
                if 1 <= self.current_slide <= len(self.deck.slides):
                    current_notes = self.deck.slides[self.current_slide - 1].notes
            elif self.total_slides is not None:
                slides = [
                    {"number": i, "title": f"Slide {i}", "has_thumbnail": False, "notes": ""}
                    for i in range(1, self.total_slides + 1)
                ]
                deck_id = 0
                deck_name = None
                thumbs_ready = False
                thumbs_loading = False
                known_total = self.total_slides
            else:
                display_count = max(12, self.current_slide + 4)
                slides = [
                    {"number": i, "title": f"Slide {i}", "has_thumbnail": False, "notes": ""}
                    for i in range(1, display_count + 1)
                ]
                deck_id = 0
                deck_name = None
                thumbs_ready = False
                thumbs_loading = False
                known_total = None

            return {
                "is_presenting": is_presenting,
                "is_blacked": bool(self.is_blacked and is_presenting),
                "current_slide": self.current_slide,
                "total_slides": known_total,
                "jump_mode": self.jump_mode,
                "deck_id": deck_id,
                "deck_name": deck_name,
                "thumbs_ready": thumbs_ready,
                "thumbs_loading": thumbs_loading,
                "current_notes": current_notes,
                "preview_available": preview_available and (always_preview or is_presenting),
                "preview_source": preview_source,
                "slides": slides,
                "window": window.to_public_dict()
                if window is not None
                else WindowInfo().to_public_dict(),
            }

    def get_current_notes(self, window: WindowInfo | None = None) -> str:
        """Return speaker notes for the active matched slide, or ``""``."""
        if not self.is_active_presentation(window):
            return ""
        with self._lock:
            if self.deck is None or not self._window_matches_deck_context(
                self.deck, self._auto_deck_path, window
            ):
                return ""
            if 1 <= self.current_slide <= len(self.deck.slides):
                return self.deck.slides[self.current_slide - 1].notes
            return ""
