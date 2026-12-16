"""Phone Slider — cross-platform mobile web remote control."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version
from pathlib import Path
import tomllib

__all__ = ["__version__", "_resolve_version"]


def _resolve_version(pyproject_path: Path | None = None) -> str:
    """Resolve package version from ``pyproject.toml`` (checkout) or installed metadata."""
    toml_path = pyproject_path
    if toml_path is None:
        resolved = Path(__file__).resolve()
        if len(resolved.parents) >= 3:
            toml_path = resolved.parents[2] / "pyproject.toml"
    if toml_path is not None and toml_path.is_file():
        try:
            with toml_path.open("rb") as fp:
                data = tomllib.load(fp)
            project = data.get("project")
            if isinstance(project, dict) and project.get("name") == "phone-slider":
                ver = project.get("version")
                if isinstance(ver, str) and ver.strip():
                    return ver.strip()
        except (OSError, tomllib.TOMLDecodeError):
            pass
    try:
        return _dist_version("phone-slider")
    except PackageNotFoundError:
        return "0.0.0+unknown"


__version__ = _resolve_version()
