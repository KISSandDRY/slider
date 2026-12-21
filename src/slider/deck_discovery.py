"""Active presentation deck auto-discovery across PowerPoint COM, Linux /proc, and browsers."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request

from .deck_parsers import _DECK_EXTENSIONS, _extract_pdf_title_fast
from .window_info import WindowInfo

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
    $inShow = 0
    if ($ppt.SlideShowWindows.Count -gt 0) {
      $inShow = 1
      $cur = [int]$ppt.SlideShowWindows.Item(1).View.CurrentShowPosition
    } elseif ($ppt.ActiveWindow -and $ppt.ActiveWindow.View -and $ppt.ActiveWindow.View.Slide) {
      $cur = [int]$ppt.ActiveWindow.View.Slide.SlideIndex
    }
    if ($total -ge 1 -and $cur -gt $total) { $cur = $total }
    elseif ($cur -lt 1) { $cur = 1 }
    Write-Output ("CUR=" + $cur)
    Write-Output ("TOTAL=" + $total)
    Write-Output ("SHOW=" + $inShow)
    Write-Output ("PATH=" + $pres.FullName)
  }
}
""".strip()


@dataclass(frozen=True, slots=True)
class AppSlideProbe:
    """Live slide telemetry discovered directly from a running presentation app."""

    current_slide: int | None = None
    total_slides: int | None = None
    deck_path: Path | None = None
    in_slideshow: bool | None = None


def _strip_browser_suffix(window_title: str) -> str:
    """Return a clean tab title from Firefox/Chrome/Chromium/Edge window titles."""
    return _BROWSER_TITLE_SUFFIX_RE.sub("", (window_title or "").strip()).strip()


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


def _collect_proc_deck_candidates(proc_dir: Path) -> list[Path]:
    seen: dict[Path, None] = {}

    def _add(p: Path) -> None:
        if p.name.lower().endswith(_DECK_EXTENSIONS) and "slider-thumbs-" not in str(p):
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
                if target.startswith(("\\\\?\\", "//?/")):
                    target = target[4:]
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
        if not local.name.lower().endswith(_DECK_EXTENSIONS) or "slider-thumbs-" in str(local):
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
                tid_dirs = list(task_dir.iterdir())
            except OSError:
                tid_dirs = []
            for tid_dir in tid_dirs:
                try:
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


def _find_named_deck_in_folders(
    named_file: str,
    *,
    priority_cands: list[Path],
    extra_folders: list[Path],
) -> Path | None:
    named_lower = named_file.lower()
    for cand in priority_cands:
        if cand.name.lower() == named_lower and cand.is_file():
            return cand
    checked: set[Path] = set()
    for folder in extra_folders:
        if folder in checked:
            continue
        checked.add(folder)
        probe_path = folder / named_file
        with contextlib.suppress(OSError):
            if probe_path.is_file():
                return probe_path
    return None


def _collect_recent_folder_decks(
    extra_folders: list[Path],
    *,
    exclude: set[Path],
    limit: int = 30,
) -> list[Path]:
    folder_files: list[tuple[int, Path]] = []
    seen_folders: set[Path] = set()
    for folder in extra_folders:
        if folder in seen_folders or not folder.is_dir():
            continue
        seen_folders.add(folder)
        try:
            entries = list(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.name.lower().endswith(_DECK_EXTENSIONS) or entry in exclude:
                continue
            with contextlib.suppress(OSError):
                st = entry.stat()
                if entry.is_file():
                    folder_files.append((st.st_mtime_ns, entry))
    folder_files.sort(key=lambda item: item[0], reverse=True)
    return [entry for _mt, entry in folder_files[:limit]]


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
    tab_lower = _strip_browser_suffix(title).lower()
    if not tab_lower or tab_lower in _GENERIC_BROWSER_TITLES:
        return None

    proc_cands = (
        _collect_proc_tree_candidates(window.pid, proc_root)
        if (plat.startswith("linux") and window.pid)
        else []
    )
    recent_cands = _recent_xbel_decks(xbel_path)
    extra_folders = [*search_dirs, Path.cwd(), *_user_deck_folders(home_dir)]

    named = _DECK_FILENAME_RE.search(title)
    if named:
        found = _find_named_deck_in_folders(
            named.group(1),
            priority_cands=[*proc_cands, *recent_cands],
            extra_folders=extra_folders,
        )
        if found is not None:
            return found

    recent_pool = list(dict.fromkeys([*proc_cands, *recent_cands]))
    recent_pool.extend(_collect_recent_folder_decks(extra_folders, exclude=set(recent_pool)))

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
                try:
                    if probe_path.is_file():
                        return probe_path
                except OSError:
                    continue
            return None

    return candidates[0] if candidates else None


def probe_windows_powerpoint(
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> AppSlideProbe | None:
    """Query Microsoft PowerPoint COM automation via PowerShell on Windows."""
    ps = which("powershell.exe") or which("powershell")
    if not ps:
        return None
    extra_kw: dict[str, object] = (
        {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    )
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
            **extra_kw,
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
    raw_show = parsed.get("SHOW", "")
    in_slideshow: bool | None = (raw_show == "1") if raw_show in ("0", "1") else None
    raw_path = parsed.get("PATH", "")
    deck_path: Path | None = None
    if raw_path and not raw_path.startswith(("http://", "https://")):
        candidate = Path(raw_path)
        with contextlib.suppress(OSError):
            if candidate.is_file():
                deck_path = candidate
    if cur is None and tot is None and deck_path is None:
        return None
    return AppSlideProbe(
        current_slide=cur, total_slides=tot, deck_path=deck_path, in_slideshow=in_slideshow
    )
