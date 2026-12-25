"""Slide deck file parsing (.pptx/.odp/.pdf), thumbnail rendering, and bounded disk cache."""

from __future__ import annotations

from collections.abc import Callable
import concurrent.futures
import contextlib
from dataclasses import dataclass, field
import hashlib
import itertools
import json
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
import xml.etree.ElementTree as ET
import zipfile

from .preview import compute_signatures_from_image

logger = logging.getLogger(__name__)

_PPTX_SLIDE_RE = re.compile(r"^ppt/slides/slide(\d+)\.xml$")
_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page\b(?!s)")
_PDF_TITLE_RE = re.compile(rb"/Title\s*\(((?:\\.|[^()\\]){1,240})\)")
_PDFINFO_PAGES_RE = re.compile(r"^Pages:\s+(\d+)", re.MULTILINE)
_PDFINFO_TITLE_RE = re.compile(r"^Title:\s*(.+)$", re.MULTILINE)
_DECK_EXTENSIONS = (".pptx", ".odp", ".pdf")

_MAX_XML_MEMBER_BYTES = 16 * 1024 * 1024
_MAX_ARCHIVE_XML_BYTES = 32 * 1024 * 1024
_MAX_ZIP_COMPRESSION_RATIO = 150.0
_MAX_DECK_SLIDES = 2000
_MAX_PDF_FALLBACK_BYTES = 32 * 1024 * 1024
_MAX_NOTES_CHARS = 4000
_IGNORED_NOTE_PH_TYPES = frozenset({"sldNum", "ftr", "hdr", "dt"})
_IGNORED_ODP_NOTE_CLASSES = frozenset({"page-number", "footer", "header", "date-time"})

_DISK_CACHE_VERSION = 2
_MAX_CACHED_DECKS = 12
_MAX_CACHE_BYTES = 120 * 1024 * 1024

_DECK_ID_LOCK = threading.Lock()
_DECK_ID_COUNTER = itertools.count(1)


def _next_deck_id() -> int:
    with _DECK_ID_LOCK:
        return next(_DECK_ID_COUNTER)


def _deck_file_stamp(path: Path) -> tuple[int, int]:
    """Return a cheap ``(mtime_ns, size)`` freshness stamp for *path*."""
    try:
        st = path.stat()
    except OSError:
        return (0, 0)
    return (int(st.st_mtime_ns), int(st.st_size))


_MAX_FULL_HASH_BYTES = 32 * 1024 * 1024
_PARTIAL_HASH_SLICE_BYTES = 128 * 1024


def _hash_deck_content(resolved: Path, size: int) -> str:
    """Compute a fast SHA-256 content digest (full <= 32 MiB, 3-point sample if larger)."""
    digest = hashlib.sha256()
    with resolved.open("rb") as fh:
        if size <= _MAX_FULL_HASH_BYTES:
            while chunk := fh.read(65536):
                digest.update(chunk)
        else:
            digest.update(fh.read(_PARTIAL_HASH_SLICE_BYTES))
            mid = max(0, (size // 2) - (_PARTIAL_HASH_SLICE_BYTES // 2))
            fh.seek(mid)
            digest.update(fh.read(_PARTIAL_HASH_SLICE_BYTES))
            fh.seek(max(0, size - _PARTIAL_HASH_SLICE_BYTES))
            digest.update(fh.read(_PARTIAL_HASH_SLICE_BYTES))
    return digest.hexdigest()[:16]


def default_deck_cache_dir() -> Path:
    """Return the XDG/LocalAppData directory used for cached slide thumbnails and signatures."""
    override = os.environ.get("SLIDER_CACHE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        return base / "slider" / "Cache" / "decks"
    base = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache"))).expanduser()
    return base / "slider" / "decks"


def deck_cache_key(path: Path) -> str | None:
    """Compute a content-addressed freshness key for *path* (path, mtime, size, and SHA-256 digest)."""
    try:
        resolved = path.resolve()
        st = resolved.stat()
        content_hash = _hash_deck_content(resolved, int(st.st_size))
    except OSError:
        return None
    raw = f"{resolved}|{st.st_mtime_ns}|{st.st_size}|{content_hash}".encode()
    return hashlib.sha256(raw).hexdigest()[:24]


class DeckError(ValueError):
    """Raised when a presentation deck file cannot be read or parsed."""


@dataclass(slots=True)
class SlideInfo:
    """Metadata for a single slide/page in the overview grid."""

    number: int
    title: str = ""
    thumbnail_path: Path | None = None
    notes: str = ""
    content_hash: str = ""

    def to_public_dict(
        self,
        *,
        thumbs_ready: bool | None = None,
        include_notes: bool = True,
        changed: bool = False,
        added: bool = False,
    ) -> dict[str, Any]:
        has_thumb = (
            bool(thumbs_ready and self.thumbnail_path is not None)
            if thumbs_ready is not None
            else (self.thumbnail_path is not None and self.thumbnail_path.is_file())
        )
        out: dict[str, Any] = {
            "number": self.number,
            "title": self.title or f"Slide {self.number}",
            "has_thumbnail": has_thumb,
            "notes": self.notes if include_notes else "",
        }
        if changed:
            out["changed"] = True
        if added:
            out["added"] = True
        return out


@dataclass
class PresentationDeck:
    """Loaded deck metadata plus optional temporary or disk-cached slide thumbnails."""

    source_path: Path
    deck_type: str
    slides: list[SlideInfo]
    deck_title: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    _thumb_dir: tempfile.TemporaryDirectory[str] | None = None
    thumbs_ready: bool = False
    thumbs_loading: bool = False
    on_thumbs_ready: Callable[[], None] | None = None
    deck_id: int = field(default_factory=_next_deck_id)
    _signatures: list[tuple[tuple[float, ...], tuple[float, ...]] | None] = field(default_factory=list)
    _closed: threading.Event = field(default_factory=threading.Event)
    _sig_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _thumb_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def is_closed(self) -> bool:
        return self._closed.is_set()

    def get_thumb_dir_path(self) -> Path | None:
        with self._thumb_lock:
            return Path(self._thumb_dir.name) if self._thumb_dir is not None else None

    def release_thumb_dir(self) -> None:
        with self._thumb_lock:
            td = self._thumb_dir
            self._thumb_dir = None
        if td is not None:
            with contextlib.suppress(OSError, PermissionError):
                td.cleanup()

    @property
    def total_slides(self) -> int:
        return len(self.slides)

    def to_info_dict(self) -> dict[str, Any]:
        """Return sanitized presentation file metadata for the Deck Info modal."""
        size_bytes = 0
        modified_ts = 0.0
        try:
            st = self.source_path.stat()
            size_bytes = int(st.st_size)
            modified_ts = round(float(st.st_mtime), 3)
        except OSError:
            pass
        notes_count = sum(1 for s in self.slides if bool(s.notes and s.notes.strip()))
        meta = dict(self.metadata) if self.metadata else {}
        if self.deck_title and not meta.get("title"):
            meta["title"] = self.deck_title
        return {
            "deck_id": self.deck_id,
            "file_name": self.source_path.name,
            "file_path": str(self.source_path),
            "format": self.deck_type.upper(),
            "size_bytes": size_bytes,
            "modified_ts": modified_ts,
            "total_slides": len(self.slides),
            "notes_count": notes_count,
            "thumbs_ready": bool(self.thumbs_ready),
            "thumbs_loading": bool(self.thumbs_loading),
            "metadata": meta,
        }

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
        self.release_thumb_dir()


def _deserialize_signatures(
    raw_sigs: object, expected_count: int
) -> list[tuple[tuple[float, ...], tuple[float, ...]] | None] | None:
    if not isinstance(raw_sigs, list) or len(raw_sigs) != expected_count:
        return None
    parsed: list[tuple[tuple[float, ...], tuple[float, ...]] | None] = []
    for item in raw_sigs:
        if item is None:
            parsed.append(None)
            continue
        if (
            not isinstance(item, list)
            or len(item) != 2
            or not isinstance(item[0], list)
            or not isinstance(item[1], list)
        ):
            return None
        try:
            full_vec = tuple(float(v) for v in item[0])
            center_vec = tuple(float(v) for v in item[1])
        except (TypeError, ValueError):
            return None
        parsed.append((full_vec, center_vec))
    return parsed


def _load_cached_deck_artifacts(entry_dir: Path, deck: PresentationDeck) -> bool:
    manifest_path = entry_dir / "manifest.json"
    if not manifest_path.is_file():
        return False
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if (
        not isinstance(manifest, dict)
        or manifest.get("version") != _DISK_CACHE_VERSION
        or manifest.get("slide_count") != len(deck.slides)
        or not deck.slides
    ):
        return False

    thumb_paths: list[Path] = []
    for slide in deck.slides:
        candidate = entry_dir / f"slide-{slide.number}.jpg"
        if not candidate.is_file() or candidate.stat().st_size <= 0:
            return False
        thumb_paths.append(candidate)

    for slide, thumb_path in zip(deck.slides, thumb_paths, strict=False):
        slide.thumbnail_path = thumb_path
    deck.thumbs_ready = True

    sig_path = entry_dir / "signatures.json"
    if sig_path.is_file():
        try:
            loaded_sigs = json.loads(sig_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            loaded_sigs = None
        parsed_sigs = _deserialize_signatures(loaded_sigs, len(deck.slides))
        if parsed_sigs is not None:
            with deck._sig_lock:
                deck._signatures = parsed_sigs

    manifest["last_used_at"] = time.time()
    with contextlib.suppress(OSError):
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return True


def _prune_deck_cache(
    cache_root: Path,
    *,
    keep_dir: Path | None = None,
    max_entries: int = _MAX_CACHED_DECKS,
    max_bytes: int = _MAX_CACHE_BYTES,
) -> None:
    if not cache_root.is_dir():
        return
    entries: list[tuple[float, int, Path]] = []
    for child in cache_root.iterdir():
        try:
            if not child.is_dir():
                continue
            last_used = child.stat().st_mtime
        except OSError:
            continue
        manifest_path = child / "manifest.json"
        if manifest_path.is_file():
            with contextlib.suppress(OSError, json.JSONDecodeError, TypeError, ValueError):
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(manifest, dict) and manifest.get("last_used_at") is not None:
                    last_used = float(manifest["last_used_at"])
        total_size = 0
        with contextlib.suppress(OSError):
            for f in child.iterdir():
                if f.is_file():
                    total_size += f.stat().st_size
        entries.append((last_used, total_size, child))

    entries.sort(key=lambda item: item[0], reverse=True)
    kept_bytes = 0
    kept_count = 0
    for _last_used, size_bytes, child in entries:
        if keep_dir is not None and child == keep_dir:
            kept_bytes += size_bytes
            kept_count += 1
            continue
        if kept_count < max_entries and kept_bytes + size_bytes <= max_bytes:
            kept_bytes += size_bytes
            kept_count += 1
            continue
        shutil.rmtree(child, ignore_errors=True)


def _save_cached_deck_artifacts(
    cache_root: Path,
    cache_key: str,
    deck: PresentationDeck,
    *,
    max_entries: int = _MAX_CACHED_DECKS,
    max_bytes: int = _MAX_CACHE_BYTES,
) -> bool:
    if not deck.thumbs_ready or not deck.slides or deck._closed.is_set():
        return False
    entry_dir = cache_root / cache_key
    stage_dir = cache_root / f".{cache_key}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        cache_root.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(stage_dir, ignore_errors=True)
        stage_dir.mkdir(parents=True, exist_ok=True)
        total_bytes = 0
        for slide in deck.slides:
            src = slide.thumbnail_path
            if src is None or not src.is_file():
                shutil.rmtree(stage_dir, ignore_errors=True)
                return False
            dst = stage_dir / f"slide-{slide.number}.jpg"
            shutil.copy2(src, dst)
            total_bytes += dst.stat().st_size

        with deck._sig_lock:
            sigs_snapshot = list(deck._signatures) if len(deck._signatures) == len(deck.slides) else []
        if sigs_snapshot:
            serializable_sigs = [
                [list(pair[0]), list(pair[1])] if pair is not None else None for pair in sigs_snapshot
            ]
            sig_file = stage_dir / "signatures.json"
            sig_file.write_text(json.dumps(serializable_sigs), encoding="utf-8")
            total_bytes += sig_file.stat().st_size

        manifest_file = stage_dir / "manifest.json"
        manifest_file.write_text(
            json.dumps(
                {
                    "version": _DISK_CACHE_VERSION,
                    "slide_count": len(deck.slides),
                    "last_used_at": time.time(),
                    "size_bytes": total_bytes,
                }
            ),
            encoding="utf-8",
        )
        if entry_dir.exists():
            shutil.rmtree(entry_dir, ignore_errors=True)
        os.replace(stage_dir, entry_dir)
        for slide in deck.slides:
            slide.thumbnail_path = entry_dir / f"slide-{slide.number}.jpg"
    except OSError as exc:
        logger.debug("Could not persist deck cache entry %s: %s", entry_dir, exc)
        shutil.rmtree(stage_dir, ignore_errors=True)
        return False

    with contextlib.suppress(OSError):
        _prune_deck_cache(
            cache_root,
            keep_dir=entry_dir,
            max_entries=max_entries,
            max_bytes=max_bytes,
        )
    return True


def _parse_xml_safe(xml_bytes: bytes) -> ET.Element:
    """Parse XML while rejecting DOCTYPE/ENTITY declarations (mitigates XML entity expansion)."""
    head_upper = xml_bytes[:4096].upper()
    if b"<!DOCTYPE" in head_upper or b"<!ENTITY" in head_upper:
        raise DeckError("Deck XML contains disallowed DOCTYPE/ENTITY declarations.")
    parser = ET.XMLParser()
    expat_parser = getattr(parser, "parser", None)
    if expat_parser is not None:

        def _reject_dtd(*_args: object) -> None:
            raise DeckError("Deck XML contains disallowed DTD/entity declarations.")

        expat_parser.StartDoctypeDeclHandler = _reject_dtd
        expat_parser.EntityDeclHandler = _reject_dtd
    return ET.fromstring(xml_bytes, parser=parser)


def _read_zip_xml_limited(
    zf: zipfile.ZipFile,
    member: str,
    path: Path,
    *,
    budget: list[int] | None = None,
) -> bytes:
    info = zf.getinfo(member)
    if info.file_size > _MAX_XML_MEMBER_BYTES:
        raise DeckError(f"Deck XML entry {member!r} in {path} exceeds size limit.")
    if (
        info.file_size > 65536
        and info.compress_size > 0
        and (info.file_size / info.compress_size) > _MAX_ZIP_COMPRESSION_RATIO
    ):
        raise DeckError(f"Deck XML entry {member!r} in {path} has suspicious compression ratio.")
    with zf.open(info, "r") as zfp:
        data = zfp.read(_MAX_XML_MEMBER_BYTES + 1)
    if len(data) > _MAX_XML_MEMBER_BYTES:
        raise DeckError(f"Deck XML entry {member!r} in {path} exceeds decompressed size limit.")
    if (
        len(data) > 65536
        and info.compress_size > 0
        and (len(data) / info.compress_size) > _MAX_ZIP_COMPRESSION_RATIO
    ):
        raise DeckError(f"Deck XML entry {member!r} in {path} exceeds compression ratio limit.")
    if budget is not None:
        budget[0] += len(data)
        if budget[0] > _MAX_ARCHIVE_XML_BYTES:
            raise DeckError(f"Deck archive {path} exceeds total XML decompression budget.")
    return data


def _trim_notes(lines: list[str]) -> str:
    joined = "\n".join(line for line in lines if line).strip()
    if len(joined) > _MAX_NOTES_CHARS:
        return joined[: _MAX_NOTES_CHARS - 1].rstrip() + "…"
    return joined


def _extract_pptx_notes_text(xml_bytes: bytes) -> str:
    try:
        root = _parse_xml_safe(xml_bytes)
    except (DeckError, ET.ParseError):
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
    *,
    budget: list[int] | None = None,
    notes_cache: dict[str, str] | None = None,
) -> str:
    rels_member = f"{posixpath.dirname(slide_member)}/_rels/{posixpath.basename(slide_member)}.rels"
    if rels_member not in available:
        return ""
    try:
        rels_root = _parse_xml_safe(_read_zip_xml_limited(zf, rels_member, path, budget=budget))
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
        if notes_cache is not None and resolved in notes_cache:
            return notes_cache[resolved]
        try:
            notes_bytes = _read_zip_xml_limited(zf, resolved, path, budget=budget)
        except DeckError:
            return ""
        extracted = _extract_pptx_notes_text(notes_bytes)
        if notes_cache is not None:
            notes_cache[resolved] = extracted
        return extracted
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
            if len(numbered) > _MAX_DECK_SLIDES:
                raise DeckError(f"PPTX archive exceeds slide limit ({_MAX_DECK_SLIDES}): {path}")

            budget = [0]
            notes_cache: dict[str, str] = {}
            slides: list[SlideInfo] = []
            for idx, (_, member) in enumerate(numbered, start=1):
                title = ""
                xml_bytes = b""
                try:
                    xml_bytes = _read_zip_xml_limited(zf, member, path, budget=budget)
                    root = _parse_xml_safe(xml_bytes)
                    texts = [
                        elem.text.strip()
                        for elem in root.iter()
                        if elem.tag.endswith("}t") and elem.text and elem.text.strip()
                    ]
                    if texts:
                        title = " ".join(texts[:2])[:80]
                except ET.ParseError:
                    pass
                notes = _extract_pptx_slide_notes(
                    zf, member, path, available, budget=budget, notes_cache=notes_cache
                )
                content_hash = hashlib.sha256(xml_bytes + b"\0" + notes.encode("utf-8")).hexdigest()[:16]
                slides.append(SlideInfo(number=idx, title=title, notes=notes, content_hash=content_hash))
            return slides
    except (zipfile.BadZipFile, OSError) as exc:
        raise DeckError(f"Invalid PPTX file {path}: {exc}") from exc


def _extract_odp_slides(path: Path) -> list[SlideInfo]:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "content.xml" not in zf.namelist():
                raise DeckError(f"Missing content.xml in ODP archive: {path}")
            budget = [0]
            root = _parse_xml_safe(_read_zip_xml_limited(zf, "content.xml", path, budget=budget))
    except (zipfile.BadZipFile, ET.ParseError, OSError) as exc:
        raise DeckError(f"Invalid ODP file {path}: {exc}") from exc

    pages = [elem for elem in root.iter() if elem.tag.endswith("}page")]
    if not pages:
        raise DeckError(f"No <draw:page> slides found in ODP file: {path}")
    if len(pages) > _MAX_DECK_SLIDES:
        raise DeckError(f"ODP archive exceeds slide limit ({_MAX_DECK_SLIDES}): {path}")

    slides: list[SlideInfo] = []
    for idx, page in enumerate(pages, start=1):
        title = _extract_odp_page_title(page)
        notes = _extract_odp_slide_notes(page)
        page_bytes = ET.tostring(page, encoding="utf-8")
        content_hash = hashlib.sha256(page_bytes).hexdigest()[:16]
        slides.append(SlideInfo(number=idx, title=title, notes=notes, content_hash=content_hash))
    return slides


def compute_slide_diff(
    old_deck: PresentationDeck,
    new_deck: PresentationDeck,
) -> dict[str, Any]:
    """Compare two versions of a deck and report changed/added/removed slide indices."""
    old_slides = old_deck.slides
    new_slides = new_deck.slides
    shared = min(len(old_slides), len(new_slides))
    changed: list[int] = []
    for idx in range(shared):
        prev_s = old_slides[idx]
        cur_s = new_slides[idx]
        if prev_s.content_hash and cur_s.content_hash:
            if prev_s.content_hash != cur_s.content_hash:
                changed.append(idx + 1)
                continue
        elif prev_s.title != cur_s.title or prev_s.notes != cur_s.notes:
            changed.append(idx + 1)
            continue
        # Fallback for PDFs or visual-only edits when thumbnails are already available
        old_thumb = old_deck.get_thumbnail_bytes(idx + 1)
        new_thumb = new_deck.get_thumbnail_bytes(idx + 1)
        if old_thumb is not None and new_thumb is not None and old_thumb != new_thumb:
            changed.append(idx + 1)

    added = list(range(len(old_slides) + 1, len(new_slides) + 1))
    removed_count = max(0, len(old_slides) - len(new_slides))
    return {
        "deck_id": new_deck.deck_id,
        "deck_name": new_deck.source_path.name,
        "old_total": len(old_slides),
        "new_total": len(new_slides),
        "changed_slides": changed,
        "added_slides": added,
        "removed_count": removed_count,
        "reloaded_at": round(time.time(), 3),
    }


def _decode_pdf_literal_bytes(raw_val: bytes) -> str:
    """Decode a PDF literal string (supports basic backslash escapes & UTF-16BE BOM)."""
    unescaped = bytearray()
    i = 0
    n = len(raw_val)
    while i < n:
        ch = raw_val[i]
        if ch == 0x5C and i + 1 < n:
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


def _read_pdf_metadata_and_pages(
    path: Path,
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[int, str]:
    resolved_pdf = path.resolve()
    pdf_title = ""
    pdfinfo = which("pdfinfo")
    if pdfinfo:
        try:
            res = run(
                [pdfinfo, "--", str(resolved_pdf)],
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
                        pdf_title = _extract_pdf_title_fast(resolved_pdf)
                    return max(1, min(_MAX_DECK_SLIDES, int(match.group(1)))), pdf_title
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        pdf_size = resolved_pdf.stat().st_size
        if pdf_size > _MAX_PDF_FALLBACK_BYTES:
            raise DeckError(f"PDF exceeds fallback scan limit ({_MAX_PDF_FALLBACK_BYTES} bytes): {path}")
        raw = resolved_pdf.read_bytes()
    except OSError as exc:
        raise DeckError(f"Could not read PDF {path}: {exc}") from exc
    count = len(_PDF_PAGE_RE.findall(raw))
    if count <= 0:
        raise DeckError(f"Could not determine page count for PDF: {path}")
    if not pdf_title:
        pdf_title = _extract_pdf_title_from_bytes(raw[:32768]) or _extract_pdf_title_from_bytes(
            raw[-32768:]
        )
    return min(_MAX_DECK_SLIDES, count), pdf_title


_WINDOWS_POWERPOINT_EXPORT_PS = """
$ErrorActionPreference = 'Stop'
$deckPath = [System.IO.Path]::GetFullPath($env:SLIDER_EXPORT_DECK)
$deckName = [System.IO.Path]::GetFileName($deckPath)
$outDir = [System.IO.Path]::GetFullPath($env:SLIDER_EXPORT_DIR)
$app = $null
$createdApp = $false
$pres = $null
$openedPres = $false
try {
  try {
    $app = [Runtime.InteropServices.Marshal]::GetActiveObject('PowerPoint.Application')
  } catch {
    $app = $null
  }
  if ($app) {
    foreach ($p in @($app.Presentations)) {
      try {
        $pFull = [System.IO.Path]::GetFullPath($p.FullName)
        if ([string]::Equals($pFull, $deckPath, [System.StringComparison]::OrdinalIgnoreCase)) {
          $pres = $p
          break
        }
      } catch {}
    }
    if (-not $pres -and $app.SlideShowWindows.Count -gt 0) {
      try {
        $p = $app.SlideShowWindows.Item(1).Presentation
        $pFull = [System.IO.Path]::GetFullPath($p.FullName)
        if ([string]::Equals($pFull, $deckPath, [System.StringComparison]::OrdinalIgnoreCase)) {
          $pres = $p
        }
      } catch {}
    }
    if (-not $pres -and $app.ActivePresentation) {
      try {
        if ([string]::Equals([string]$app.ActivePresentation.Name, $deckName, [System.StringComparison]::OrdinalIgnoreCase)) {
          $pres = $app.ActivePresentation
        }
      } catch {}
    }
  } else {
    $app = New-Object -ComObject PowerPoint.Application
    $createdApp = $true
  }
  if (-not $pres) {
    $pres = $app.Presentations.Open($deckPath, -1, 0, 0)
    $openedPres = $true
  }
  $sw = [double]$pres.PageSetup.SlideWidth
  $sh = [double]$pres.PageSetup.SlideHeight
  $w = 960
  if ($sw -gt 0 -and $sh -gt 0) {
    $h = [int][Math]::Round($w * $sh / $sw)
    if ($h -lt 240) { $h = 240 }
    if ($h -gt 960) { $h = 960 }
  } else {
    $h = 540
  }
  $count = [int]$pres.Slides.Count
  for ($i = 1; $i -le $count; $i++) {
    $slide = $pres.Slides.Item($i)
    $dst = Join-Path $outDir ("slide-$i.jpg")
    $slide.Export($dst, 'JPG', $w, $h)
  }
  Write-Output "EXPORTED=$count"
} finally {
  if ($openedPres -and $pres) {
    try { $pres.Close() } catch {}
  }
  if ($createdApp -and $app) {
    try { $app.Quit() } catch {}
  }
}
""".strip()

_WINDOWS_WINRT_PDF_EXPORT_PS = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
$asTaskAction = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'
})[0]
function Await-Op($op, $resultType) {
  $task = $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($op))
  $task.Wait() | Out-Null
  return $task.Result
}
function Await-Act($act) {
  $task = $asTaskAction.Invoke($null, @($act))
  $task.Wait() | Out-Null
}
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.StorageFolder,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.CreationCollisionOption,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.FileAccessMode,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Data.Pdf.PdfDocument,Windows.Data.Pdf,ContentType=WindowsRuntime] | Out-Null
[Windows.Data.Pdf.PdfPageRenderOptions,Windows.Data.Pdf,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapEncoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
$pdfPath = [System.IO.Path]::GetFullPath($env:SLIDER_EXPORT_PDF)
$outDir = [System.IO.Path]::GetFullPath($env:SLIDER_EXPORT_DIR)
$file = Await-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($pdfPath)) ([Windows.Storage.StorageFile])
$pdf = Await-Op ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
$folder = Await-Op ([Windows.Storage.StorageFolder]::GetFolderFromPathAsync($outDir)) ([Windows.Storage.StorageFolder])
$opts = New-Object Windows.Data.Pdf.PdfPageRenderOptions
$opts.DestinationWidth = 960
$opts.BitmapEncoderId = [Windows.Graphics.Imaging.BitmapEncoder]::JpegEncoderId
for ($i = 0; $i -lt $pdf.PageCount; $i++) {
  $page = $pdf.GetPage([uint32]$i)
  try {
    $outFile = Await-Op ($folder.CreateFileAsync("slide-$($i + 1).jpg", [Windows.Storage.CreationCollisionOption]::ReplaceExisting)) ([Windows.Storage.StorageFile])
    $stream = Await-Op ($outFile.OpenAsync([Windows.Storage.FileAccessMode]::ReadWrite)) ([Windows.Storage.Streams.IRandomAccessStream])
    try {
      Await-Act ($page.RenderToStreamAsync($stream, $opts))
    } finally {
      $stream.Dispose()
    }
  } finally {
    $page.Dispose()
  }
}
Write-Output "EXPORTED=$($pdf.PageCount)"
""".strip()


def _thumb_sort_key(path: Path) -> tuple[int, str]:
    suffix_num = path.stem.rsplit("-", 1)[-1]
    return (int(suffix_num) if suffix_num.isdigit() else 0, path.name)


def _assign_generated_thumbnails(
    thumb_root: Path,
    deck: PresentationDeck,
    source_name: str,
) -> bool:
    if deck.is_closed():
        return False
    generated = sorted(thumb_root.glob("slide-*.jpg"), key=_thumb_sort_key)
    for slide, jpg in zip(deck.slides, generated, strict=False):
        slide.thumbnail_path = jpg
    deck.thumbs_ready = bool(generated)
    if generated:
        logger.debug("Generated %d slide thumbnails from %s", len(generated), source_name)
    return deck.thumbs_ready


def _windows_subprocess_kwargs() -> dict[str, Any]:
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def _find_powershell(which: Callable[[str], str | None]) -> str | None:
    return which("powershell.exe") or which("powershell")


def _render_windows_powerpoint_thumbnails(
    deck_path: Path,
    deck: PresentationDeck,
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> bool:
    """Export slide thumbnails natively via Microsoft PowerPoint COM on Windows."""
    ps = _find_powershell(which)
    thumb_root = deck.get_thumb_dir_path()
    if not ps or thumb_root is None:
        return False
    resolved_deck = deck_path.resolve()
    env = {
        **os.environ,
        "SLIDER_EXPORT_DECK": str(resolved_deck),
        "SLIDER_EXPORT_DIR": str(thumb_root),
    }
    try:
        res = run(
            [ps, "-NoProfile", "-Command", _WINDOWS_POWERPOINT_EXPORT_PS],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=45,
            check=False,
            env=env,
            **_windows_subprocess_kwargs(),
        )
        if res.returncode != 0:
            logger.debug("PowerPoint COM thumbnail export failed: %s", res.stderr.strip())
            return False
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("PowerPoint COM thumbnail export error: %s", exc)
        return False
    return _assign_generated_thumbnails(thumb_root, deck, resolved_deck.name)


def _render_windows_winrt_pdf_thumbnails(
    pdf_path: Path,
    deck: PresentationDeck,
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> bool:
    """Render PDF slide thumbnails natively via Windows 10/11 WinRT PdfDocument."""
    ps = _find_powershell(which)
    thumb_root = deck.get_thumb_dir_path()
    if not ps or thumb_root is None:
        return False
    resolved_pdf = pdf_path.resolve()
    env = {
        **os.environ,
        "SLIDER_EXPORT_PDF": str(resolved_pdf),
        "SLIDER_EXPORT_DIR": str(thumb_root),
    }
    try:
        res = run(
            [ps, "-NoProfile", "-Command", _WINDOWS_WINRT_PDF_EXPORT_PS],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=45,
            check=False,
            env=env,
            **_windows_subprocess_kwargs(),
        )
        if res.returncode != 0:
            logger.debug("Windows WinRT PDF thumbnail export failed: %s", res.stderr.strip())
            return False
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("Windows WinRT PDF thumbnail export error: %s", exc)
        return False
    return _assign_generated_thumbnails(thumb_root, deck, resolved_pdf.name)


def _render_pdf_thumbnails(
    pdf_path: Path,
    deck: PresentationDeck,
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> bool:
    pdftoppm = which("pdftoppm")
    thumb_root = deck.get_thumb_dir_path()
    if not pdftoppm or thumb_root is None:
        return False
    resolved_pdf = pdf_path.resolve()
    prefix = thumb_root / "slide"
    try:
        res = run(
            [pdftoppm, "-jpeg", "-scale-to", "960", "--", str(resolved_pdf), str(prefix)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            **_windows_subprocess_kwargs(),
        )
        if res.returncode != 0:
            logger.debug("pdftoppm thumbnail generation failed: %s", res.stderr.strip())
            return False
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("pdftoppm execution failed: %s", exc)
        return False
    return _assign_generated_thumbnails(thumb_root, deck, resolved_pdf.name)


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


def _can_render_thumbnails(
    suffix: str,
    *,
    which: Callable[[str], str | None],
    platform: str | None = None,
) -> bool:
    """Return True when at least one thumbnail renderer is available for *suffix*."""
    plat = platform if platform is not None else sys.platform
    has_pdftoppm = bool(which("pdftoppm"))
    has_win_ps = bool(plat == "win32" and _find_powershell(which))
    if suffix == ".pdf":
        return has_pdftoppm or has_win_ps
    has_soffice = bool(_find_soffice(which, platform=plat))
    if suffix == ".pptx":
        return has_win_ps or (has_soffice and has_pdftoppm)
    if suffix == ".odp":
        return has_soffice and (has_pdftoppm or has_win_ps)
    return False


def _convert_deck_to_pdf_via_soffice(
    deck_path: Path,
    deck: PresentationDeck,
    *,
    plat: str,
    which: Callable[[str], str | None],
    run: Callable[..., subprocess.CompletedProcess[str]],
) -> Path | None:
    soffice = _find_soffice(which, platform=plat)
    thumb_root = deck.get_thumb_dir_path()
    if not soffice or thumb_root is None:
        return None
    # Use an isolated UserInstallation profile so headless conversion still succeeds
    # when LibreOffice Impress is already open with the presentation on the host.
    lo_profile = thumb_root / "_lo_profile"
    lo_profile.mkdir(parents=True, exist_ok=True)
    profile_uri = lo_profile.resolve().as_uri()
    try:
        res = run(
            [
                soffice,
                f"-env:UserInstallation={profile_uri}",
                "--headless",
                "--norestore",
                "--nolockcheck",
                "--convert-to",
                "pdf",
                "--outdir",
                str(thumb_root),
                str(deck_path.resolve()),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=45,
            check=False,
            **_windows_subprocess_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        shutil.rmtree(lo_profile, ignore_errors=True)
    if res.returncode != 0 or deck.is_closed():
        return None
    converted = thumb_root / f"{deck_path.stem}.pdf"
    return converted if converted.is_file() else next(thumb_root.glob("*.pdf"), None)


def _render_deck_thumbnails_worker(
    deck_path: Path,
    suffix: str,
    deck: PresentationDeck,
    *,
    plat: str,
    which: Callable[[str], str | None],
    run: Callable[..., subprocess.CompletedProcess[str]],
    disk_cache_active: bool,
    resolved_cache_root: Path,
    cache_key: str | None,
) -> None:
    try:
        if deck._closed.is_set():
            return
        rendered = False
        if suffix == ".pptx" and plat == "win32":
            rendered = _render_windows_powerpoint_thumbnails(deck_path, deck, which=which, run=run)
        if not rendered and not deck.is_closed():
            pdf_for_thumbs = (
                deck_path
                if suffix == ".pdf"
                else _convert_deck_to_pdf_via_soffice(deck_path, deck, plat=plat, which=which, run=run)
            )
            if pdf_for_thumbs is not None and not deck.is_closed():
                if which("pdftoppm"):
                    rendered = _render_pdf_thumbnails(pdf_for_thumbs, deck, which=which, run=run)
                if not rendered and plat == "win32" and not deck.is_closed():
                    _render_windows_winrt_pdf_thumbnails(pdf_for_thumbs, deck, which=which, run=run)
        if deck.thumbs_ready and not deck.is_closed():
            deck.get_signatures()
            if (
                disk_cache_active
                and cache_key is not None
                and _save_cached_deck_artifacts(resolved_cache_root, cache_key, deck)
            ):
                deck.release_thumb_dir()
    finally:
        deck.thumbs_loading = False
        if deck.on_thumbs_ready is not None and not deck.is_closed():
            deck.on_thumbs_ready()


def _extract_xml_text_by_suffix(root: ET.Element, suffix: str) -> str:
    for elem in root.iter():
        if (elem.tag.endswith(f"}}{suffix}") or elem.tag == suffix) and elem.text:
            cleaned = elem.text.strip()
            if cleaned:
                return cleaned[:200]
    return ""


def _extract_pptx_metadata(path: Path) -> dict[str, str]:
    """Read standard Dublin Core & Office metadata from ``docProps/core.xml`` and ``app.xml``."""
    meta: dict[str, str] = {}
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            budget = [0]
            if "docProps/core.xml" in names:
                core = _parse_xml_safe(
                    _read_zip_xml_limited(zf, "docProps/core.xml", path, budget=budget)
                )
                for key, tag in (
                    ("title", "title"),
                    ("author", "creator"),
                    ("subject", "subject"),
                    ("last_modified_by", "lastModifiedBy"),
                    ("created", "created"),
                    ("modified", "modified"),
                ):
                    val = _extract_xml_text_by_suffix(core, tag)
                    if val:
                        meta[key] = val
            if "docProps/app.xml" in names:
                app = _parse_xml_safe(_read_zip_xml_limited(zf, "docProps/app.xml", path, budget=budget))
                for key, tag in (
                    ("application", "Application"),
                    ("format_hint", "PresentationFormat"),
                    ("company", "Company"),
                ):
                    val = _extract_xml_text_by_suffix(app, tag)
                    if val:
                        meta[key] = val
    except (zipfile.BadZipFile, ET.ParseError, DeckError, OSError):
        pass
    return meta


def _extract_odp_metadata(path: Path) -> dict[str, str]:
    """Read OpenDocument metadata from ``meta.xml`` inside an ``.odp`` archive."""
    meta: dict[str, str] = {}
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "meta.xml" not in zf.namelist():
                return meta
            budget = [0]
            root = _parse_xml_safe(_read_zip_xml_limited(zf, "meta.xml", path, budget=budget))
            for key, tag in (
                ("title", "title"),
                ("author", "initial-creator"),
                ("subject", "subject"),
                ("application", "generator"),
                ("created", "creation-date"),
                ("modified", "date"),
            ):
                val = _extract_xml_text_by_suffix(root, tag)
                if val:
                    meta[key] = val
            if "author" not in meta:
                creator = _extract_xml_text_by_suffix(root, "creator")
                if creator:
                    meta["author"] = creator
    except (zipfile.BadZipFile, ET.ParseError, DeckError, OSError):
        pass
    return meta


def _extract_pdf_extra_metadata(
    path: Path,
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, str]:
    """Read extra PDF metadata (Author, Creator, Producer, Page size) via ``pdfinfo`` if available."""
    meta: dict[str, str] = {}
    pdfinfo = which("pdfinfo")
    if not pdfinfo:
        return meta
    try:
        res = run(
            [pdfinfo, "--", str(path.resolve())],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
            check=False,
        )
        if res.returncode != 0:
            return meta
        field_map = {
            "Title": "title",
            "Author": "author",
            "Subject": "subject",
            "Creator": "application",
            "Producer": "producer",
            "Page size": "page_size",
            "CreationDate": "created",
            "ModDate": "modified",
        }
        for line in res.stdout.splitlines():
            if ":" not in line:
                continue
            raw_k, raw_v = line.split(":", 1)
            mapped = field_map.get(raw_k.strip())
            val = raw_v.strip()
            if mapped and val:
                meta[mapped] = val[:200]
    except (OSError, subprocess.SubprocessError):
        pass
    return meta


def load_deck(
    path: str | Path,
    *,
    render_thumbnails: bool = True,
    async_thumbnails: bool = True,
    use_disk_cache: bool = True,
    cache_dir: Path | None = None,
    on_thumbs_ready: Callable[[], None] | None = None,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> PresentationDeck:
    """Load slide count, titles, and optional disk-cached thumbnails from a deck file."""
    deck_path = Path(path)
    if not deck_path.is_file():
        raise DeckError(f"Deck file not found: {deck_path}")

    plat = platform if platform is not None else sys.platform
    suffix = deck_path.suffix.lower()
    deck_title = ""
    deck_meta: dict[str, Any] = {}
    if suffix == ".pptx":
        slides = _extract_pptx_slides(deck_path)
        deck_meta = _extract_pptx_metadata(deck_path)
        deck_title = str(deck_meta.get("title") or "")
    elif suffix == ".odp":
        slides = _extract_odp_slides(deck_path)
        deck_meta = _extract_odp_metadata(deck_path)
        deck_title = str(deck_meta.get("title") or "")
    elif suffix == ".pdf":
        page_count, deck_title = _read_pdf_metadata_and_pages(deck_path, which=which, run=run)
        deck_meta = _extract_pdf_extra_metadata(deck_path, which=which, run=run)
        if deck_title and not deck_meta.get("title"):
            deck_meta["title"] = deck_title
        slides = [SlideInfo(number=i) for i in range(1, page_count + 1)]
    else:
        raise DeckError(f"Unsupported deck format {suffix!r}; expected '.pptx', '.odp', or '.pdf'.")

    custom_tools = which is not shutil.which or run is not subprocess.run
    cache_override = bool(cache_dir is not None or os.environ.get("SLIDER_CACHE_DIR", "").strip())
    disk_cache_active = bool(
        use_disk_cache and render_thumbnails and (not custom_tools or cache_override)
    )
    resolved_cache_root = cache_dir if cache_dir is not None else default_deck_cache_dir()
    key = deck_cache_key(deck_path) if disk_cache_active else None

    if disk_cache_active and key is not None:
        cached_deck = PresentationDeck(
            source_path=deck_path,
            deck_type=suffix.lstrip("."),
            slides=slides,
            deck_title=deck_title,
            metadata=deck_meta,
            on_thumbs_ready=on_thumbs_ready,
        )
        if _load_cached_deck_artifacts(resolved_cache_root / key, cached_deck):
            logger.debug("Loaded %d cached thumbnails for %s", len(slides), deck_path.name)
            return cached_deck

    can_render = render_thumbnails and _can_render_thumbnails(suffix, which=which, platform=plat)
    thumb_dir = tempfile.TemporaryDirectory(prefix="slider-thumbs-") if can_render else None
    deck = PresentationDeck(
        source_path=deck_path,
        deck_type=suffix.lstrip("."),
        slides=slides,
        deck_title=deck_title,
        metadata=deck_meta,
        on_thumbs_ready=on_thumbs_ready,
        _thumb_dir=thumb_dir,
    )

    if can_render:
        deck.thumbs_loading = True
        if async_thumbnails:
            threading.Thread(
                target=_render_deck_thumbnails_worker,
                args=(deck_path, suffix, deck),
                kwargs={
                    "plat": plat,
                    "which": which,
                    "run": run,
                    "disk_cache_active": disk_cache_active,
                    "resolved_cache_root": resolved_cache_root,
                    "cache_key": key,
                },
                daemon=True,
            ).start()
        else:
            _render_deck_thumbnails_worker(
                deck_path,
                suffix,
                deck,
                plat=plat,
                which=which,
                run=run,
                disk_cache_active=disk_cache_active,
                resolved_cache_root=resolved_cache_root,
                cache_key=key,
            )

    return deck
