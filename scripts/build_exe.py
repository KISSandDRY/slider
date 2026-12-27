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
    """Create a multi-size ``.ico`` file for Windows executables when Pillow is present."""
    if importlib.util.find_spec("PIL") is None:
        return None
    from PIL import Image, ImageDraw

    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = max(2, size // 16)
    draw.rounded_rectangle(
        (pad, pad, size - pad, size - pad),
        radius=size // 5,
        fill=(24, 98, 224, 255),
        outline=(96, 165, 250, 255),
        width=max(2, size // 32),
    )
    cx, cy = size // 2, size // 2
    tri = [
        (cx - size // 5, cy - size // 4),
        (cx + size // 4, cy),
        (cx - size // 5, cy + size // 4),
    ]
    draw.polygon(tri, fill=(255, 255, 255, 255))
    img.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return ico_path


QT6_EXCLUDED_MODULES: tuple[str, ...] = (
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DRender",
    "PySide6.QtBluetooth",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtNfc",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtPositioning",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickWidgets",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSql",
    "PySide6.QtStateMachine",
    "PySide6.QtTest",
    "PySide6.QtTextToSpeech",
    "PySide6.QtWebChannel",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebSockets",
)

QT6_PLATFORM_PLUGIN_GLOBS: dict[str, tuple[tuple[str, str], ...]] = {
    "windows": (
        ("platforms", "qwindows*.dll"),
        ("platforms", "qoffscreen*.dll"),
        ("styles", "qmodernwindowsstyle*.dll"),
        ("iconengines", "qsvgicon*.dll"),
        ("imageformats", "qsvg*.dll"),
        ("imageformats", "qjpeg*.dll"),
    ),
    "macos": (
        ("platforms", "qcocoa*.dylib"),
        ("platforms", "qoffscreen*.dylib"),
        ("iconengines", "libqsvgicon*.dylib"),
        ("imageformats", "libqsvg*.dylib"),
        ("imageformats", "libqjpeg*.dylib"),
    ),
    "linux": (
        ("platforms", "libqxcb*.so*"),
        ("platforms", "libqwayland*.so*"),
        ("platforms", "libqoffscreen*.so*"),
        ("wayland-shell-integration", "*.so*"),
        ("wayland-decoration-client", "*.so*"),
        ("wayland-graphics-integration-client", "*.so*"),
        ("platformthemes", "*.so*"),
        ("xcbglintegrations", "*.so*"),
        ("iconengines", "libqsvgicon*.so*"),
        ("imageformats", "libqsvg*.so*"),
        ("imageformats", "libqjpeg*.so*"),
    ),
}


def _find_qt6_plugins_dir() -> Path | None:
    """Locate the installed PySide6 Qt plugins directory without starting a QApplication."""
    spec = importlib.util.find_spec("PySide6")
    if spec is None or not spec.submodule_search_locations:
        return None
    pkg_root = Path(next(iter(spec.submodule_search_locations)))
    for rel in ("Qt/plugins", "plugins"):
        candidate = pkg_root / rel
        if candidate.is_dir():
            return candidate
    return None


def collect_qt6_pyinstaller_args(
    os_tag: str,
    data_sep: str,
    *,
    plugins_dir: Path | None = None,
) -> tuple[list[str], list[str]]:
    """Return ``(extra_cli_args, extra_hidden_imports)`` locking down explicit Qt6 plugins."""
    extra_args: list[str] = []
    extra_hidden = ["PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets", "PySide6.QtSvg"]
    for mod in QT6_EXCLUDED_MODULES:
        extra_args.extend(["--exclude-module", mod])

    resolved_plugins = plugins_dir if plugins_dir is not None else _find_qt6_plugins_dir()
    if resolved_plugins is None or not resolved_plugins.is_dir():
        return extra_args, extra_hidden

    for subdir, pattern in QT6_PLATFORM_PLUGIN_GLOBS.get(os_tag, ()):
        src_sub = resolved_plugins / subdir
        if not src_sub.is_dir():
            continue
        dest_dir = f"PySide6/Qt/plugins/{subdir}" if os_tag != "windows" else f"PySide6/plugins/{subdir}"
        for match in sorted(src_sub.glob(pattern)):
            if match.is_file():
                extra_args.extend(["--add-binary", f"{match}{data_sep}{dest_dir}"])
    return extra_args, extra_hidden


def smoke_test_binary(
    binary_path: Path,
    *,
    expected_version: str | None = None,
    expect_qt: bool = False,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[bool, str]:
    """Run clean-environment smoke checks against a built Slider standalone binary."""
    resolved = binary_path.resolve()
    if not resolved.is_file():
        return False, f"Binary not found: {resolved}"

    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PYTHONPATH", "PYTHONHOME", "SLIDER_LAUNCH_MODE")
    }
    clean_env["QT_QPA_PLATFORM"] = "offscreen"

    with tempfile.TemporaryDirectory(prefix="slider-smoke-") as tmp_cwd:
        ver_proc = run(
            [str(resolved), "--version"],
            cwd=tmp_cwd,
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if ver_proc.returncode != 0:
            return False, f"--version failed (rc={ver_proc.returncode}): {ver_proc.stderr.strip()}"
        ver_out = ver_proc.stdout.strip()
        if expected_version and f"slider {expected_version}" not in ver_out:
            return False, f"Unexpected --version output: {ver_out!r} (expected {expected_version!r})"

        doc_proc = run(
            [str(resolved), "--doctor", "--json"],
            cwd=tmp_cwd,
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if doc_proc.returncode != 0:
            return False, f"--doctor --json failed (rc={doc_proc.returncode}): {doc_proc.stderr.strip()}"
        try:
            doctor = json.loads(doc_proc.stdout)
        except json.JSONDecodeError as exc:
            return False, f"--doctor --json returned invalid JSON: {exc}"
        if not doctor.get("version") or "mdns" not in doctor or "overlay" not in doctor:
            return False, "Missing required diagnostics keys in --doctor --json output"
        if expect_qt and not (doctor.get("tray") or {}).get("pyside6"):
            return (
                False,
                "Expected bundled PySide6 Qt6 support in binary, but doctor reported pyside6=False",
            )

    return True, f"Smoke test passed ({ver_out})"


def _append_optional_pyinstaller_deps(
    args: list[str],
    hidden_imports: list[str],
    *,
    os_tag: str,
    data_sep: str,
    find_spec: Callable[[str], object | None],
    qt_plugins_dir: Path | None,
) -> None:
    if find_spec("PIL") is not None:
        hidden_imports.extend(["PIL.Image", "PIL.ImageDraw"])
    if find_spec("qrcode") is not None:
        hidden_imports.append("qrcode")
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
    if find_spec("PySide6") is not None:
        qt_args, qt_hidden = collect_qt6_pyinstaller_args(os_tag, data_sep, plugins_dir=qt_plugins_dir)
        args.extend(qt_args)
        hidden_imports.extend(qt_hidden)
    if find_spec("pyqtgraph") is not None:
        hidden_imports.extend(["pyqtgraph", "numpy"])
        args.extend(["--collect-submodules", "pyqtgraph"])
    if find_spec("qtawesome") is not None:
        hidden_imports.extend(["qtawesome", "qtpy"])
        args.extend(["--collect-data", "qtawesome"])
    if find_spec("httpx") is not None:
        hidden_imports.extend(["httpx", "httpcore", "anyio", "certifi"])
    if find_spec("packaging") is not None:
        hidden_imports.append("packaging.version")
    if find_spec("tabulate") is not None:
        hidden_imports.append("tabulate")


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
    qt_plugins_dir: Path | None = None,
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
        "slider.audio_stream",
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
        "slider.retention",
        "slider.errors",
        "slider.instance_lock",
        "slider.launch_mode",
        "slider.updates",
        "slider.gui_qt",
        "slider.qt_gui",
        "slider.qt_gui.animations",
        "slider.qt_gui.bridge",
        "slider.qt_gui.charts",
        "slider.qt_gui.dialogs",
        "slider.qt_gui.icons",
        "slider.qt_gui.models",
        "slider.qt_gui.page_clients",
        "slider.qt_gui.page_config",
        "slider.qt_gui.page_dev",
        "slider.qt_gui.page_logs_telemetry",
        "slider.qt_gui.page_reports",
        "slider.qt_gui.page_room",
        "slider.qt_gui.page_session",
        "slider.qt_gui.palette",
        "slider.qt_gui.settings_dialog",
        "slider.qt_gui.theme",
        "slider.qt_gui.tray",
        "slider.qt_gui.updater_dialog",
        "slider.qt_gui.widgets",
        "slider.qt_gui.window",
        "slider.mdns",
        "slider.tui",
        "slider.ctl",
        "slider.session_file",
        "slider.backends.windows",
        "slider.backends.macos",
        "slider.backends.linux_ydotool",
        "slider.backends.linux_xdotool",
        "slider.backends.linux_wtype",
        "slider.backends.mock",
    ]

    if include_optional:
        _append_optional_pyinstaller_deps(
            args,
            hidden_imports,
            os_tag=os_tag,
            data_sep=data_sep,
            find_spec=find_spec,
            qt_plugins_dir=qt_plugins_dir,
        )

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
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Run clean-environment --version and --doctor --json smoke tests on the built binary.",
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
            ("PySide6", "PySide6"),
            ("pyqtgraph", "pyqtgraph"),
            ("numpy", "numpy"),
            ("qtawesome", "qtawesome"),
            ("httpx", "httpx"),
            ("packaging", "packaging"),
            ("tabulate", "tabulate"),
        )
        if not args.minimal and importlib.util.find_spec(mod) is None
    ]
    if missing_optional:
        print(
            f"[BUILD] Note: optional packages not installed ({', '.join(missing_optional)}). "
            'Run `pip install -e ".[qr,preview,tray,tls,gui]" --group build` to bundle them too.',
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
    if args.smoke_test:
        expect_qt = (not args.minimal) and (importlib.util.find_spec("PySide6") is not None)
        ok, summary = smoke_test_binary(
            artifact,
            expected_version=read_project_version() if args.include_version else None,
            expect_qt=expect_qt,
        )
        print(f"[SMOKE] {summary}", flush=True)
        if not ok:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
