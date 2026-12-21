#!/usr/bin/env python3
"""Build a standalone single-file Slider executable (Linux ELF / Windows .exe)."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import tomllib

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"


def read_project_version(pyproject_path: Path | None = None) -> str:
    """Read ``[project].version`` from ``pyproject.toml``."""
    target = pyproject_path or (REPO_ROOT / "pyproject.toml")
    with target.open("rb") as fp:
        data = tomllib.load(fp)
    version = str(data.get("project", {}).get("version", "")).strip()
    if not version:
        raise ValueError(f"Could not read [project].version from {target}")
    return version


def _normalize_os_tag(platform_name: str) -> str:
    lower = platform_name.lower()
    if lower.startswith("win"):
        return "windows"
    if lower.startswith("linux"):
        return "linux"
    if lower == "darwin" or lower.startswith("mac"):
        return "macos"
    return lower


def _normalize_arch_tag(machine: str) -> str:
    lower = machine.lower()
    if lower in ("amd64", "x86_64", "x64"):
        return "x86_64"
    if lower in ("arm64", "aarch64"):
        return "arm64"
    if lower in ("x86", "i386", "i686"):
        return "x86"
    return lower or "unknown"


def default_binary_stem(
    *,
    platform_name: str | None = None,
    machine: str | None = None,
    version: str | None = None,
    include_version: bool = False,
) -> str:
    """Return the PyInstaller ``--name`` stem (without ``.exe`` suffix)."""
    os_tag = _normalize_os_tag(platform_name or sys.platform)
    arch_tag = _normalize_arch_tag(machine or platform.machine())
    if include_version:
        ver = version or read_project_version()
        return f"slider-v{ver}-{os_tag}-{arch_tag}"
    return f"slider-{os_tag}-{arch_tag}"


def expected_binary_path(
    dist_dir: Path,
    stem: str,
    *,
    platform_name: str | None = None,
    onefile: bool = True,
) -> Path:
    """Compute the final executable path produced by PyInstaller."""
    is_windows = _normalize_os_tag(platform_name or sys.platform) == "windows"
    exe_name = f"{stem}.exe" if is_windows and not stem.endswith(".exe") else stem
    return (dist_dir / exe_name) if onefile else (dist_dir / stem / exe_name)


def _generate_windows_ico(ico_path: Path) -> Path | None:
    """Create a multi-size ``.ico`` file from ``tray.build_tray_icon_image`` when Pillow is present."""
    if importlib.util.find_spec("PIL") is None:
        return None
    if str(SRC_DIR) not in sys.path:
        sys.path.insert(0, str(SRC_DIR))
    from slider.tray import build_tray_icon_image

    img = build_tray_icon_image(256)
    img.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return ico_path


def build_pyinstaller_args(
    *,
    repo_root: Path = REPO_ROOT,
    dist_dir: Path | None = None,
    work_dir: Path | None = None,
    spec_dir: Path | None = None,
    stem: str,
    onefile: bool = True,
    platform_name: str | None = None,
    icon_path: Path | None = None,
    build_info_path: Path | None = None,
    include_optional: bool = True,
    find_spec: Callable[[str], object | None] = importlib.util.find_spec,
    has_dist_metadata: bool | None = None,
) -> list[str]:
    """Assemble PyInstaller CLI arguments for a reproducible Slider build."""
    plat = platform_name or sys.platform
    os_tag = _normalize_os_tag(plat)
    data_sep = ";" if os_tag == "windows" else ":"
    resolved_dist = dist_dir or (repo_root / "dist")
    resolved_work = work_dir or (repo_root / "build" / "pyinstaller")
    resolved_spec = spec_dir or resolved_work

    if str(repo_root / "src") not in sys.path:
        sys.path.insert(0, str(repo_root / "src"))
    from slider.state import WEB_ASSET_FILES

    web_dir = repo_root / "src" / "slider" / "web"
    args: list[str] = [
        "--noconfirm",
        "--clean",
        "--onefile" if onefile else "--onedir",
        "--console",
        "--name",
        stem.removesuffix(".exe"),
        "--distpath",
        str(resolved_dist),
        "--workpath",
        str(resolved_work),
        "--specpath",
        str(resolved_spec),
        "--paths",
        str(repo_root / "src"),
        "--add-data",
        f"{repo_root / 'pyproject.toml'}{data_sep}.",
    ]
    for asset_name in WEB_ASSET_FILES:
        args.extend(["--add-data", f"{web_dir / asset_name}{data_sep}slider/web"])
    if os_tag == "linux":
        args.extend(
            [
                "--add-data",
                f"{repo_root / 'src' / 'slider' / 'tray_appindicator.py'}{data_sep}slider",
                "--add-data",
                f"{repo_root / 'src' / 'slider' / 'overlay_linux.py'}{data_sep}slider",
            ]
        )
    if build_info_path is not None:
        args.extend(["--add-data", f"{build_info_path}{data_sep}."])

    if has_dist_metadata is None:
        try:
            importlib.metadata.distribution("slider")
            has_dist_metadata = True
        except importlib.metadata.PackageNotFoundError:
            has_dist_metadata = False
    if has_dist_metadata:
        args.extend(["--copy-metadata", "slider"])

    if icon_path is not None and os_tag == "windows":
        args.extend(["--icon", str(icon_path)])

    hidden_imports = [
        "slider.annotations",
        "slider.overlay",
        "slider.overlay_linux",
        "slider.overlay_win32",
        "slider.rehearsal",
        "slider.qa",
        "slider.reactions",
        "slider.stage_handoff",
        "slider.telemetry",
        "slider.privacy_guard",
        "slider.config_lint",
        "slider.cli_completions",
        "slider.join_security",
        "slider.reports",
        "slider.gui_qt",
        "slider.mdns",
        "slider.tui",
        "slider.ctl",
        "slider.session_file",
        "slider.tray",
        "slider.tray_appindicator",
        "slider.backends.windows",
        "slider.backends.macos",
        "slider.backends.linux_ydotool",
        "slider.backends.linux_xdotool",
        "slider.backends.linux_wtype",
        "slider.backends.mock",
    ]
    if find_spec("tkinter") is not None:
        hidden_imports.append("tkinter")

    if include_optional:
        if find_spec("PIL") is not None:
            hidden_imports.extend(["PIL.Image", "PIL.ImageDraw"])
        if find_spec("qrcode") is not None:
            hidden_imports.append("qrcode")
        if find_spec("pystray") is not None:
            hidden_imports.append("pystray")
            args.extend(["--collect-submodules", "pystray"])
        if find_spec("cryptography") is not None:
            hidden_imports.extend(
                [
                    "cryptography.x509",
                    "cryptography.hazmat.primitives.asymmetric.ec",
                    "cryptography.hazmat.primitives.hashes",
                    "cryptography.hazmat.primitives.serialization",
                ]
            )
            args.extend(["--collect-submodules", "cryptography"])

    for mod in hidden_imports:
        args.extend(["--hidden-import", mod])

    args.append(str(repo_root / "main.py"))
    return args


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build a standalone Slider executable via PyInstaller.")
    parser.add_argument(
        "--name",
        default=None,
        help="Custom output binary name (default: auto OS/arch stem).",
    )
    parser.add_argument(
        "--include-version",
        action="store_true",
        help="Include v<version> from pyproject.toml in the default output name.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "dist",
        help="Directory where the executable will be placed (default: dist/).",
    )
    parser.add_argument(
        "--onedir",
        action="store_true",
        help="Build a directory bundle instead of a single-file binary.",
    )
    parser.add_argument(
        "--minimal",
        action="store_true",
        help="Skip bundling optional tray/Pillow/qrcode extras even if installed.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the resolved PyInstaller command without executing it.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    onefile = not args.onedir
    stem = args.name or default_binary_stem(include_version=args.include_version)
    dist_dir = args.output_dir.resolve()

    if not args.dry_run and importlib.util.find_spec("PyInstaller") is None:
        print(
            "PyInstaller is not installed in the current environment.\n"
            'Install build tools + optional extras with:\n  pip install -e ".[qr,preview,tray]" --group build',
            file=sys.stderr,
        )
        return 2

    missing_optional = [
        pkg
        for pkg, mod in (
            ("qrcode", "qrcode"),
            ("pillow", "PIL"),
            ("pystray", "pystray"),
            ("cryptography", "cryptography"),
        )
        if not args.minimal and importlib.util.find_spec(mod) is None
    ]
    if missing_optional:
        print(
            f"[BUILD] Note: optional packages not installed ({', '.join(missing_optional)}). "
            'Run `pip install -e ".[qr,preview,tray,tls]" --group build` to bundle them too.',
            flush=True,
        )

    with tempfile.TemporaryDirectory(prefix="slider-build-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        ico_path: Path | None = None
        if sys.platform == "win32" and not args.minimal and not args.dry_run:
            ico_path = _generate_windows_ico(tmp_path / "slider.ico")

        build_info_path: Path | None = None
        if str(SRC_DIR) not in sys.path:
            sys.path.insert(0, str(SRC_DIR))
        from slider import _resolve_commit

        commit_sha = _resolve_commit(REPO_ROOT)
        if commit_sha:
            build_info_path = tmp_path / "_build_info.json"
            build_info_path.write_text(
                json.dumps({"commit": commit_sha}) + "\n",
                encoding="utf-8",
            )

        pyinstaller_args = build_pyinstaller_args(
            repo_root=REPO_ROOT,
            dist_dir=dist_dir,
            work_dir=tmp_path / "work",
            spec_dir=tmp_path / "spec",
            stem=stem,
            onefile=onefile,
            icon_path=ico_path,
            build_info_path=build_info_path,
            include_optional=not args.minimal,
        )

        cmd = [sys.executable, "-m", "PyInstaller", *pyinstaller_args]
        if args.dry_run:
            print("Command:", " ".join(cmd))
            print("Expected artifact:", expected_binary_path(dist_dir, stem, onefile=onefile))
            return 0

        os.makedirs(dist_dir, exist_ok=True)
        print(f"[BUILD] Packaging standalone binary ({stem})...", flush=True)
        proc = subprocess.run(cmd, cwd=REPO_ROOT, check=False)
        if proc.returncode != 0:
            return proc.returncode

    artifact = expected_binary_path(dist_dir, stem, onefile=onefile)
    if not artifact.is_file():
        print(f"[BUILD] Expected artifact missing: {artifact}", file=sys.stderr)
        return 1
    size_mb = artifact.stat().st_size / (1024 * 1024)
    print(f"[BUILD] Created {artifact} ({size_mb:.1f} MiB)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
