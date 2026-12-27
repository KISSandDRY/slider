"""Tests for standalone PyInstaller executable packaging helper and frozen resource loading."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "src"))
sys.path.insert(0, str(ROOT_DIR / "scripts"))

import build_exe  # noqa: E402

from slider import state as state_mod  # noqa: E402


class PackagingTests(unittest.TestCase):
    def test_default_binary_stem_and_expected_paths(self) -> None:
        self.assertEqual(
            build_exe.default_binary_stem(
                platform_name="linux", machine="x86_64", version="1.2.3", include_version=False
            ),
            "slider-linux-x86_64",
        )
        self.assertEqual(
            build_exe.default_binary_stem(
                platform_name="win32", machine="AMD64", version="1.2.3", include_version=True
            ),
            "slider-v1.2.3-windows-x86_64",
        )
        self.assertEqual(
            build_exe.default_binary_stem(
                platform_name="linux", machine="aarch64", version="1.2.3", include_version=True
            ),
            "slider-v1.2.3-linux-arm64",
        )

        win_path = build_exe.expected_binary_path(
            Path("dist"), "slider-windows-x86_64", platform_name="win32", onefile=True
        )
        self.assertEqual(win_path, Path("dist/slider-windows-x86_64.exe"))

        lin_path = build_exe.expected_binary_path(
            Path("dist"), "slider-linux-x86_64", platform_name="linux", onefile=False
        )
        self.assertEqual(lin_path, Path("dist/slider-linux-x86_64/slider-linux-x86_64"))

    def test_build_pyinstaller_args_windows_and_linux_with_optional_extras(self) -> None:
        fake_find = lambda mod: object() if mod in ("PIL", "qrcode", "cryptography") else None  # noqa: E731
        win_args = build_exe.build_pyinstaller_args(
            stem="slider-windows-x86_64",
            platform_name="win32",
            icon_path=Path("build/icon.ico"),
            find_spec=fake_find,
            has_dist_metadata=True,
        )
        joined = " ".join(win_args)
        self.assertIn("--onefile", win_args)
        self.assertIn("--console", win_args)
        self.assertIn("--copy-metadata", win_args)
        self.assertIn(";slider/web", joined)
        self.assertIn("PIL.Image", win_args)
        self.assertIn("cryptography.x509", win_args)
        self.assertIn("--collect-submodules", win_args)
        self.assertIn("--icon", win_args)
        self.assertNotIn("pystray", win_args)

        lin_minimal = build_exe.build_pyinstaller_args(
            stem="slider-linux-x86_64",
            platform_name="linux",
            include_optional=False,
            find_spec=fake_find,
            has_dist_metadata=False,
        )
        self.assertIn(f"{ROOT_DIR / 'src' / 'slider' / 'web' / 'index.html'}:slider/web", lin_minimal)
        self.assertNotIn("__pycache__", " ".join(lin_minimal))
        self.assertNotIn("pystray", lin_minimal)
        self.assertNotIn("--copy-metadata", lin_minimal)

    def test_web_assets_on_disk_match_registry_and_mime_table(self) -> None:
        from slider.server import STATIC_MIME_TYPES

        web_dir = ROOT_DIR / "src" / "slider" / "web"
        on_disk = {
            p.name
            for p in web_dir.iterdir()
            if p.is_file() and p.name != "__init__.py" and not p.name.endswith(".pyc")
        }
        registered = set(state_mod.WEB_ASSET_FILES)
        self.assertEqual(on_disk, registered)
        self.assertEqual(set(STATIC_MIME_TYPES.keys()), registered - {"index.html"})

    def test_dry_run_and_missing_pyinstaller_message(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = build_exe.main(["--dry-run", "--include-version"])
        self.assertEqual(rc, 0)
        self.assertIn("PyInstaller", buf.getvalue())
        self.assertIn("Expected artifact:", buf.getvalue())

        err = io.StringIO()
        with (
            patch("build_exe.importlib.util.find_spec", return_value=None),
            contextlib.redirect_stderr(err),
        ):
            rc_missing = build_exe.main(["--include-version"])
        self.assertEqual(rc_missing, 2)
        self.assertIn("--group build", err.getvalue())

    def test_frozen_meipass_web_asset_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp)
            web_dir = bundle_dir / "slider" / "web"
            web_dir.mkdir(parents=True)
            (web_dir / "index.html").write_text("<html>frozen-ok</html>", encoding="utf-8")
            with (
                patch.object(state_mod.resources, "files", side_effect=FileNotFoundError("no pkg")),
                patch.object(sys, "_MEIPASS", str(bundle_dir), create=True),
            ):
                data = state_mod._load_web_asset("index.html")
                self.assertEqual(data, b"<html>frozen-ok</html>")


if __name__ == "__main__":
    unittest.main()


class WorkflowSchemaTests(unittest.TestCase):
    """Catch GitHub Actions step keys placed outside ``with:`` (workflow fails in 0s on GitHub)."""

    STEP_KEYS = frozenset(
        {
            "name",
            "id",
            "if",
            "uses",
            "with",
            "env",
            "continue-on-error",
            "timeout-minutes",
            "shell",
            "working-directory",
            "run",
        }
    )

    def test_workflow_step_keys_are_valid(self) -> None:
        import re

        root = Path(__file__).resolve().parents[1] / ".github" / "workflows"
        for wf in sorted(root.glob("*.yml")):
            lines = wf.read_text(encoding="utf-8").splitlines()
            step_indent: int | None = None
            for no, line in enumerate(lines, 1):
                m = re.match(r"^(\s*)- (\w[\w-]*):", line)
                if m and m.group(2) in self.STEP_KEYS:
                    step_indent = len(m.group(1)) + 2
                    continue
                if step_indent is None or not line.strip() or line.lstrip().startswith("#"):
                    continue
                indent = len(line) - len(line.lstrip())
                if indent < step_indent:
                    step_indent = None
                    continue
                key = re.match(r"^(\w[\w-]*):", line.strip())
                if indent == step_indent and key:
                    self.assertIn(
                        key.group(1), self.STEP_KEYS, f"{wf.name}:{no} invalid step key {key.group(1)!r}"
                    )
