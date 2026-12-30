"""Opt-in GitHub Releases update check & verified asset download helper.

Never contacts any external host unless explicitly triggered or opted in by the user.
Prefers ``httpx`` + ``packaging`` when installed (part of ``slider[gui]``), with
clean stdlib ``urllib`` / regex fallbacks for minimal installs.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import threading
from typing import Any
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from . import __commit__, __version__
from ._security import atomic_write_private_json, const_eq
from .retention import default_prefs_path

logger = logging.getLogger(__name__)

DEFAULT_GITHUB_REPO = "KISSandDRY/slider"
_ALLOWED_ASSET_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "github-releases.githubusercontent.com",
    }
)
_SHA256_LINE_RE = re.compile(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")
_SEMVER_RE = re.compile(
    r"^v?(\d+)\.(\d+)\.(\d+)(?:(?:(a|b|rc)(\d+))|(?:\.dev(\d+)))?$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ReleaseAsset:
    """Downloadable artifact attached to a GitHub Release."""

    name: str
    download_url: str
    size: int = 0
    sha256: str = ""


@dataclass(frozen=True, slots=True)
class CommitSummary:
    """Short summary of an unreleased GitHub commit ahead of the installed version/commit."""

    sha: str
    message: str
    date: str = ""
    author: str = ""


@dataclass(frozen=True, slots=True)
class UpdateCheckResult:
    """Result of an opt-in GitHub Releases + dev commit comparison check."""

    current_version: str
    latest_version: str = ""
    update_available: bool = False
    release_url: str = ""
    error: str = ""
    release_notes: str = ""
    published_at: str = ""
    prerelease: bool = False
    assets: tuple[ReleaseAsset, ...] = ()
    sha256_manifest_url: str = ""
    installed_commit: str = ""
    commits_ahead: int = 0
    dev_commits: tuple[CommitSummary, ...] = ()
    compare_url: str = ""
    local_ahead: bool = False


def parse_semver(version: str) -> tuple[int, int, int, int, int] | None:
    """Parse a PEP 440 / SemVer release string into a sortable tuple."""
    m = _SEMVER_RE.match((version or "").strip())
    if not m:
        return None
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    pre_kind = (m.group(4) or "").lower()
    pre_num = int(m.group(5) or 0)
    dev_num = m.group(6)
    if dev_num is not None:
        return (major, minor, patch, 0, int(dev_num))
    if pre_kind:
        rank = {"a": 1, "b": 2, "rc": 3}.get(pre_kind, 1)
        return (major, minor, patch, rank, pre_num)
    return (major, minor, patch, 4, 0)


def is_newer_version(latest: str, current: str) -> bool:
    """Return True when *latest* is strictly newer than *current*."""
    try:
        from packaging.version import InvalidVersion, Version

        return bool(Version(latest.strip().lstrip("vV")) > Version(current.strip().lstrip("vV")))
    except ImportError:
        pass
    except InvalidVersion:
        pass
    a = parse_semver(latest)
    b = parse_semver(current)
    if a is None or b is None:
        return False
    return a > b


def _validate_release_url(url: str) -> str:
    parsed = urlsplit(url.strip())
    if parsed.scheme != "https" or parsed.netloc.lower() != "github.com":
        return ""
    return url.strip()


def _validate_asset_url(url: str) -> str:
    parsed = urlsplit(url.strip())
    if parsed.scheme != "https" or parsed.netloc.lower() not in _ALLOWED_ASSET_HOSTS:
        return ""
    return url.strip()


def _http_get_bytes(url: str, *, timeout: float, accept: str, user_agent: str, max_bytes: int) -> bytes:
    """Fetch HTTPS bytes using ``httpx`` when available, falling back to ``urllib``."""
    headers = {"Accept": accept, "User-Agent": user_agent}
    try:
        import httpx

        http_timeout = httpx.Timeout(timeout, connect=min(timeout, 5.0))
        with httpx.Client(timeout=http_timeout, follow_redirects=True) as client:
            resp = client.get(url, headers=headers)
            resp.raise_for_status()
            if (
                _validate_asset_url(str(resp.url)) == ""
                and urlsplit(str(resp.url)).netloc.lower() != "api.github.com"
            ):
                raise ValueError(f"Refusing redirect to untrusted host: {resp.url}")
            return bytes(resp.content[:max_bytes])
    except ImportError:
        req = Request(url, headers=headers)
        with urlopen(req, timeout=timeout) as resp:
            return bytes(resp.read(max_bytes))


def parse_sha256_manifest(text: str) -> dict[str, str]:
    """Parse a ``SHA256SUMS.txt`` manifest into ``{filename: lowercase_sha256}``."""
    out: dict[str, str] = {}
    for line in (text or "").splitlines():
        m = _SHA256_LINE_RE.match(line)
        if m:
            digest = m.group(1).lower()
            filename = Path(m.group(2).strip()).name
            if filename:
                out[filename] = digest
    return out


def _extract_assets(raw_assets: object) -> tuple[tuple[ReleaseAsset, ...], str]:
    if not isinstance(raw_assets, list):
        return (), ""
    assets: list[ReleaseAsset] = []
    manifest_url = ""
    for item in raw_assets:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        dl = _validate_asset_url(str(item.get("browser_download_url") or ""))
        if not name or not dl:
            continue
        size = int(item.get("size") or 0)
        digest_raw = str(item.get("digest") or "").strip()
        sha = digest_raw.removeprefix("sha256:").lower() if digest_raw.startswith("sha256:") else ""
        if name.upper() in ("SHA256SUMS", "SHA256SUMS.TXT", "CHECKSUMS.TXT"):
            manifest_url = dl
        assets.append(ReleaseAsset(name=name, download_url=dl, size=max(0, size), sha256=sha))
    return tuple(assets), manifest_url


def check_github_commits_ahead(
    *,
    base_ref: str,
    repo: str = DEFAULT_GITHUB_REPO,
    target_branch: str = "main",
    current_version: str = __version__,
    timeout: float = 5.0,
    fetch_json: Callable[[str, float], Any] | None = None,
) -> tuple[int, tuple[CommitSummary, ...], str]:
    """Compare *base_ref* (commit hash or release tag) against *target_branch* on GitHub.

    Returns ``(commits_ahead, recent_commits, html_compare_url)``. Never raises; returns
    ``(0, (), "")`` on network/API errors or when already up to date.
    """
    clean_repo = repo.strip().strip("/")
    clean_ref = (base_ref or "").strip()
    if not clean_ref or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", clean_repo):
        return 0, (), ""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", clean_ref):
        return 0, (), ""
    api_url = f"https://api.github.com/repos/{clean_repo}/compare/{clean_ref}...{target_branch}"
    try:
        if fetch_json is not None:
            data = fetch_json(api_url, timeout)
        else:
            raw = _http_get_bytes(
                api_url,
                timeout=timeout,
                accept="application/vnd.github+json",
                user_agent=f"Slider/{current_version}",
                max_bytes=524_288,
            )
            data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            return 0, (), ""
        ahead = max(0, int(data.get("ahead_by") or 0))
        compare_url = _validate_release_url(str(data.get("html_url") or ""))
        raw_commits = data.get("commits")
        summaries: list[CommitSummary] = []
        if isinstance(raw_commits, list):
            for item in reversed(raw_commits[-12:]):
                if not isinstance(item, dict):
                    continue
                sha = str(item.get("sha") or "")[:7]
                raw_commit = item.get("commit")
                commit_obj: dict[str, Any] = raw_commit if isinstance(raw_commit, dict) else {}
                msg_raw = str(commit_obj.get("message") or "")
                first_line = msg_raw.splitlines()[0] if msg_raw else ""
                raw_author = commit_obj.get("author")
                author_obj: dict[str, Any] = raw_author if isinstance(raw_author, dict) else {}
                summaries.append(
                    CommitSummary(
                        sha=sha,
                        message=first_line[:120],
                        date=str(author_obj.get("date") or "")[:10],
                        author=str(author_obj.get("name") or ""),
                    )
                )
        return ahead, tuple(summaries), compare_url
    except Exception as exc:
        logger.debug("Could not compare GitHub commits (%s): %s", clean_ref, exc)
        return 0, (), ""


def check_github_releases(
    *,
    current_version: str = __version__,
    installed_commit: str = __commit__,
    repo: str = DEFAULT_GITHUB_REPO,
    timeout: float = 5.0,
    include_prerelease: bool = False,
    check_commits: bool = True,
    fetch_json: Callable[[str, float], Any] | None = None,
) -> UpdateCheckResult:
    """Query GitHub's release API on explicit user opt-in (strictly HTTPS)."""
    clean_repo = repo.strip().strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", clean_repo):
        return UpdateCheckResult(
            current_version=current_version,
            error=f"Invalid GitHub repository identifier: {repo!r}",
        )
    api_url = (
        f"https://api.github.com/repos/{clean_repo}/releases?per_page=5"
        if include_prerelease
        else f"https://api.github.com/repos/{clean_repo}/releases/latest"
    )

    try:
        if fetch_json is not None:
            parsed = fetch_json(api_url, timeout)
        else:
            raw = _http_get_bytes(
                api_url,
                timeout=timeout,
                accept="application/vnd.github+json",
                user_agent=f"Slider/{current_version}",
                max_bytes=524_288,
            )
            parsed = json.loads(raw.decode("utf-8"))
        if isinstance(parsed, list):
            non_drafts = [r for r in parsed if isinstance(r, dict) and not r.get("draft")]
            if not non_drafts:
                raise ValueError("No published releases found.")
            data = non_drafts[0]
        elif isinstance(parsed, dict):
            data = parsed
        else:
            raise ValueError("Unexpected JSON payload from GitHub Releases API.")
    except (URLError, TimeoutError, OSError, ValueError, Exception) as exc:
        return UpdateCheckResult(
            current_version=current_version,
            error=f"Update check failed: {exc}",
        )

    tag = str(data.get("tag_name") or "").strip()
    latest_clean = tag.lstrip("vV")
    html_url = _validate_release_url(str(data.get("html_url") or ""))
    if not latest_clean:
        return UpdateCheckResult(
            current_version=current_version,
            error="GitHub release response did not include a tag_name.",
        )
    assets, manifest_url = _extract_assets(data.get("assets"))
    update_available = is_newer_version(latest_clean, current_version)
    local_ahead = is_newer_version(current_version, latest_clean)
    commits_ahead = 0
    dev_commits: tuple[CommitSummary, ...] = ()
    compare_url = ""
    if check_commits and not local_ahead:
        cmp_timeout = min(timeout, 3.5)
        primary_ref = installed_commit.strip() or f"v{current_version.strip().lstrip('vV')}"
        commits_ahead, dev_commits, compare_url = check_github_commits_ahead(
            base_ref=primary_ref,
            repo=clean_repo,
            current_version=current_version,
            timeout=cmp_timeout,
            fetch_json=fetch_json,
        )
        # If local commit isn't on GitHub (e.g. unpushed dev build on same version), fall back to release tag
        if (
            commits_ahead == 0
            and not compare_url
            and installed_commit.strip()
            and tag
            and tag != primary_ref
        ):
            commits_ahead, dev_commits, compare_url = check_github_commits_ahead(
                base_ref=tag,
                repo=clean_repo,
                current_version=current_version,
                timeout=cmp_timeout,
                fetch_json=fetch_json,
            )
    return UpdateCheckResult(
        current_version=current_version,
        latest_version=latest_clean,
        update_available=update_available,
        release_url=html_url or f"https://github.com/{clean_repo}/releases",
        release_notes=str(data.get("body") or "").strip()[:16_384],
        published_at=str(data.get("published_at") or "").strip(),
        prerelease=bool(data.get("prerelease", False)),
        assets=assets,
        sha256_manifest_url=manifest_url,
        installed_commit=installed_commit,
        commits_ahead=commits_ahead,
        dev_commits=dev_commits,
        compare_url=compare_url,
        local_ahead=local_ahead,
    )


def fetch_sha256_manifest(
    manifest_url: str,
    *,
    current_version: str = __version__,
    timeout: float = 5.0,
) -> dict[str, str]:
    """Download and parse a release ``SHA256SUMS.txt`` manifest over HTTPS."""
    safe_url = _validate_asset_url(manifest_url)
    if not safe_url:
        return {}
    try:
        raw = _http_get_bytes(
            safe_url,
            timeout=timeout,
            accept="text/plain,*/*",
            user_agent=f"Slider/{current_version}",
            max_bytes=131_072,
        )
        return parse_sha256_manifest(raw.decode("utf-8", errors="replace"))
    except Exception as exc:
        logger.debug("Could not fetch SHA256 manifest %s: %s", safe_url, exc)
        return {}


@dataclass(frozen=True, slots=True)
class AssetDownloadResult:
    """Outcome of a safe, verified release asset download."""

    ok: bool
    path: Path | None = None
    sha256: str = ""
    verified: bool = False
    error: str = ""


def download_and_verify_asset(
    asset: ReleaseAsset,
    dest_dir: Path,
    *,
    expected_sha256: str = "",
    current_version: str = __version__,
    timeout: float = 30.0,
    on_progress: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> AssetDownloadResult:
    """Safely download a release asset to *dest_dir* (never overwriting running binaries)."""
    safe_url = _validate_asset_url(asset.download_url)
    if not safe_url:
        return AssetDownloadResult(ok=False, error="Refused download from untrusted host.")
    safe_name = Path(asset.name).name
    if not safe_name or safe_name in (".", ".."):
        return AssetDownloadResult(ok=False, error="Invalid asset filename.")

    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / safe_name
    part = dest_dir / f".{safe_name}.slider-download.part"
    want_sha = (expected_sha256 or asset.sha256 or "").strip().lower()
    hasher = hashlib.sha256()
    received = 0
    total = max(0, asset.size)
    headers = {"Accept": "application/octet-stream", "User-Agent": f"Slider/{current_version}"}

    try:
        try:
            import httpx

            with (
                httpx.Client(timeout=timeout, follow_redirects=True) as client,
                client.stream("GET", safe_url, headers=headers) as resp,
            ):
                resp.raise_for_status()
                if not _validate_asset_url(str(resp.url)):
                    raise ValueError(f"Untrusted redirect target: {resp.url}")
                cl = int(resp.headers.get("content-length") or 0)
                if cl > 0:
                    total = cl
                with part.open("wb") as fh:
                    for chunk in resp.iter_bytes(65_536):
                        if cancel_event is not None and cancel_event.is_set():
                            raise InterruptedError("Download cancelled.")
                        fh.write(chunk)
                        hasher.update(chunk)
                        received += len(chunk)
                        if on_progress is not None:
                            on_progress(received, total)
        except ImportError:
            req = Request(safe_url, headers=headers)
            with urlopen(req, timeout=timeout) as resp, part.open("wb") as fh:
                cl = int(resp.headers.get("Content-Length") or 0)
                if cl > 0:
                    total = cl
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("Download cancelled.") from None
                    chunk = resp.read(65_536)
                    if not chunk:
                        break
                    fh.write(chunk)
                    hasher.update(chunk)
                    received += len(chunk)
                    if on_progress is not None:
                        on_progress(received, total)

        actual_sha = hasher.hexdigest().lower()
        if want_sha and not const_eq(actual_sha, want_sha):
            part.unlink(missing_ok=True)
            return AssetDownloadResult(
                ok=False,
                sha256=actual_sha,
                verified=False,
                error=f"SHA-256 mismatch! Expected {want_sha[:16]}..., got {actual_sha[:16]}...",
            )
        os.replace(part, target)
        return AssetDownloadResult(
            ok=True,
            path=target,
            sha256=actual_sha,
            verified=bool(want_sha),
        )
    except Exception as exc:
        part.unlink(missing_ok=True)
        return AssetDownloadResult(ok=False, error=str(exc))


def load_update_check_pref(*, ephemeral: bool = False, path: Path | None = None) -> bool:
    """Read the opt-in GitHub update check toggle (always False by default and in ephemeral mode)."""
    if ephemeral:
        return False
    target = path or default_prefs_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(data, dict):
        return False
    return bool(data.get("check_updates_opt_in", False))


def save_update_check_pref(enabled: bool, *, ephemeral: bool = False, path: Path | None = None) -> bool:
    """Persist the opt-in GitHub update check toggle (no-op in ephemeral mode)."""
    if ephemeral:
        return False
    target = path or default_prefs_path()
    existing: dict[str, Any] = {}
    if target.is_file():
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                existing = raw
        except (OSError, json.JSONDecodeError):
            existing = {}
    existing["version"] = 1
    existing["check_updates_opt_in"] = bool(enabled)
    try:
        atomic_write_private_json(target, existing)
        return True
    except OSError as exc:
        logger.debug("Could not persist GUI preference %s: %s", target, exc)
        return False
