"""Opt-in GitHub Releases update check helper (never contacts network unless opted in)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
from typing import Any
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from . import __version__
from ._security import atomic_write_private_json
from .retention import default_prefs_path

logger = logging.getLogger(__name__)

DEFAULT_GITHUB_REPO = "KISSandDRY/slider"
_SEMVER_RE = re.compile(
    r"^v?(\d+)\.(\d+)\.(\d+)(?:(?:(a|b|rc)(\d+))|(?:\.dev(\d+)))?$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class UpdateCheckResult:
    """Result of an opt-in GitHub Releases check."""

    current_version: str
    latest_version: str = ""
    update_available: bool = False
    release_url: str = ""
    error: str = ""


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


def check_github_releases(
    *,
    current_version: str = __version__,
    repo: str = DEFAULT_GITHUB_REPO,
    timeout: float = 5.0,
    fetch_json: Callable[[str, float], dict[str, Any]] | None = None,
) -> UpdateCheckResult:
    """Query GitHub's latest release API on explicit user opt-in (strictly HTTPS)."""
    clean_repo = repo.strip().strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", clean_repo):
        return UpdateCheckResult(
            current_version=current_version,
            error=f"Invalid GitHub repository identifier: {repo!r}",
        )
    api_url = f"https://api.github.com/repos/{clean_repo}/releases/latest"

    try:
        if fetch_json is not None:
            data = fetch_json(api_url, timeout)
        else:
            req = Request(
                api_url,
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"Slider/{current_version}",
                },
            )
            with urlopen(req, timeout=timeout) as resp:
                raw = resp.read(262_144)
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("Unexpected JSON payload from GitHub Releases API.")
            data = parsed
    except (URLError, TimeoutError, OSError, ValueError) as exc:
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
    return UpdateCheckResult(
        current_version=current_version,
        latest_version=latest_clean,
        update_available=is_newer_version(latest_clean, current_version),
        release_url=html_url or f"https://github.com/{clean_repo}/releases",
    )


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
