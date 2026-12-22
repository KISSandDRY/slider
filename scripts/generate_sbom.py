#!/usr/bin/env python3
"""Zero-dependency CycloneDX 1.5 JSON SBOM generator for Slider releases and CI."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import UTC, datetime
import importlib.metadata
import json
from pathlib import Path
import re
import tomllib
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

_DEV_ONLY_PACKAGES = frozenset(
    {
        "coverage",
        "mypy",
        "mypy-extensions",
        "pathspec",
        "pip",
        "pip-audit",
        "pluggy",
        "pyinstaller",
        "pyinstaller-hooks-contrib",
        "pytest",
        "ruff",
        "setuptools",
        "twine",
        "wheel",
    }
)


def _normalize_pkg_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower().strip("-")


def build_cyclonedx_sbom(
    *,
    pyproject_path: Path | None = None,
    include_dev: bool = False,
) -> dict[str, Any]:
    """Build a deterministic CycloneDX 1.5 JSON Software Bill of Materials."""
    target = pyproject_path or (REPO_ROOT / "pyproject.toml")
    with target.open("rb") as fp:
        meta = tomllib.load(fp).get("project", {})
    proj_name = str(meta.get("name") or "slider")
    proj_ver = str(meta.get("version") or "0.0.0")
    proj_license = str(meta.get("license") or "GPL-3.0-or-later")

    seen: set[tuple[str, str]] = set()
    components: list[dict[str, Any]] = []
    for dist in importlib.metadata.distributions():
        dist_meta: Any = dist.metadata
        raw_name = str(dist_meta.get("Name", "") or "").strip()
        version = str(dist.version or "").strip()
        if not raw_name or not version:
            continue
        norm = _normalize_pkg_name(raw_name)
        if norm == _normalize_pkg_name(proj_name):
            continue
        if not include_dev and norm in _DEV_ONLY_PACKAGES:
            continue
        key = (norm, version)
        if key in seen:
            continue
        seen.add(key)
        raw_lic = dist_meta.get("License-Expression") or dist_meta.get("License") or ""
        lic = str(raw_lic).strip()
        comp: dict[str, Any] = {
            "type": "library",
            "name": raw_name,
            "version": version,
            "purl": f"pkg:pypi/{norm}@{version}",
        }
        if lic and len(lic) <= 80 and "\n" not in lic:
            comp["licenses"] = [{"expression": lic}]
        components.append(comp)

    components.sort(key=lambda c: (c["name"].lower(), c["version"]))
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
            "component": {
                "type": "application",
                "name": proj_name,
                "version": proj_ver,
                "purl": f"pkg:pypi/{_normalize_pkg_name(proj_name)}@{proj_ver}",
                "licenses": [{"expression": proj_license}],
            },
        },
        "components": components,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate a CycloneDX 1.5 JSON SBOM for Slider.")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=REPO_ROOT / "sbom-cyclonedx.json",
        help="Output JSON file path (default: ./sbom-cyclonedx.json).",
    )
    parser.add_argument(
        "--include-dev",
        action="store_true",
        help="Include build/dev tooling packages in the SBOM.",
    )
    args = parser.parse_args(argv)
    sbom = build_cyclonedx_sbom(include_dev=bool(args.include_dev))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(sbom, indent=2) + "\n", encoding="utf-8")
    print(
        f"Generated CycloneDX SBOM: {args.output} ({len(sbom['components'])} component(s))",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
