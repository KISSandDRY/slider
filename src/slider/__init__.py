"""Slider — cross-platform mobile web remote control."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version
import json
from pathlib import Path
import re
import sys
import tomllib

__all__ = ["__commit__", "__version__", "_resolve_commit", "_resolve_version", "format_version"]

_HEX_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


def _read_git_head_commit(repo_root: Path) -> str:
    """Resolve the short 7-char Git commit hash directly from ``.git`` without spawning git."""
    git_entry = repo_root / ".git"
    if not git_entry.exists():
        return ""
    try:
        if git_entry.is_file():
            raw_ptr = git_entry.read_text(encoding="utf-8", errors="replace").strip()
            if not raw_ptr.startswith("gitdir:"):
                return ""
            git_dir = Path(raw_ptr.split(":", 1)[1].strip())
            if not git_dir.is_absolute():
                git_dir = (repo_root / git_dir).resolve()
        else:
            git_dir = git_entry

        head_file = git_dir / "HEAD"
        if not head_file.is_file():
            return ""
        head = head_file.read_text(encoding="utf-8", errors="replace").strip()
        if not head:
            return ""
        if head.startswith("ref:"):
            ref_name = head.split(":", 1)[1].strip()
            commondir_file = git_dir / "commondir"
            common_dir = git_dir
            if commondir_file.is_file():
                rel = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
                if rel:
                    common_dir = (git_dir / rel).resolve()
            for base in (git_dir, common_dir):
                ref_file = base / ref_name
                if ref_file.is_file():
                    sha = ref_file.read_text(encoding="utf-8", errors="replace").strip()
                    if _HEX_COMMIT_RE.fullmatch(sha):
                        return sha[:7].lower()
            packed = common_dir / "packed-refs"
            if packed.is_file():
                for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
                    if not line or line.startswith(("#", "^")):
                        continue
                    parts = line.split(" ", 1)
                    if (
                        len(parts) == 2
                        and parts[1].strip() == ref_name
                        and _HEX_COMMIT_RE.fullmatch(parts[0])
                    ):
                        return parts[0][:7].lower()
            return ""
        if _HEX_COMMIT_RE.fullmatch(head):
            return head[:7].lower()
    except OSError:
        return ""
    return ""


def _read_stamped_commit(candidates: tuple[Path, ...]) -> str:
    for info_path in candidates:
        if not info_path.is_file():
            continue
        try:
            data = json.loads(info_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            raw = str(data.get("commit", "")).strip()
            if _HEX_COMMIT_RE.fullmatch(raw):
                return raw[:7].lower()
    return ""


def _resolve_commit(repo_root: Path | None = None) -> str:
    """Resolve short 7-char Git commit hash from checkout ``.git`` or bundled ``_build_info.json``."""
    resolved = Path(__file__).resolve()
    root = repo_root
    if root is None and len(resolved.parents) >= 3:
        root = resolved.parents[2]
    if root is not None:
        sha = _read_git_head_commit(root)
        if sha:
            return sha
    candidates: list[Path] = []
    if root is not None:
        candidates.append(root / "_build_info.json")
    candidates.append(resolved.parent / "_build_info.json")
    meipass = getattr(sys, "_MEIPASS", None)
    if isinstance(meipass, str | Path):
        candidates.append(Path(meipass) / "_build_info.json")
    return _read_stamped_commit(tuple(candidates))


def _resolve_version(pyproject_path: Path | None = None) -> str:
    """Resolve package version from ``pyproject.toml`` (checkout/_MEIPASS) or metadata."""
    toml_path = pyproject_path
    if toml_path is None:
        resolved = Path(__file__).resolve()
        if len(resolved.parents) >= 3:
            toml_path = resolved.parents[2] / "pyproject.toml"
        if toml_path is None or not toml_path.is_file():
            meipass = getattr(sys, "_MEIPASS", None)
            if isinstance(meipass, str | Path):
                frozen_toml = Path(meipass) / "pyproject.toml"
                if frozen_toml.is_file():
                    toml_path = frozen_toml
    if toml_path is not None and toml_path.is_file():
        try:
            with toml_path.open("rb") as fp:
                data = tomllib.load(fp)
            project = data.get("project")
            if isinstance(project, dict) and project.get("name") == "slider":
                ver = project.get("version")
                if isinstance(ver, str) and ver.strip():
                    return ver.strip()
        except (OSError, tomllib.TOMLDecodeError):
            pass
    try:
        return _dist_version("slider")
    except PackageNotFoundError:
        return "0.0.0+unknown"


__version__ = _resolve_version()
__commit__ = _resolve_commit()


def format_version(version: str | None = None, commit: str | None = None) -> str:
    """Format version string with optional short Git commit hash (e.g. ``1.1.0 (ed7c476)``)."""
    ver = __version__ if version is None else version
    sha = __commit__ if commit is None else commit
    return f"{ver} ({sha})" if sha else ver
