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

from phone_slider import state as state_mod  # noqa: E402


class PackagingTests(unittest.TestCase):
    def test_default_binary_stem_and_expected_paths(self) -> None:
        self.assertEqual(
            build_exe.default_binary_stem(
                platform_name="linux", machine="x86_64", version="1.2.3", include_version=False
            ),
            "phone-slider-linux-x86_64",
        )
        self.assertEqual(
            build_exe.default_binary_stem(
                platform_name="win32", machine="AMD64", version="1.2.3", include_version=True
            ),
            "phone-slider-v1.2.3-windows-x86_64",
        )
        self.assertEqual(
            build_exe.default_binary_stem(
                platform_name="linux", machine="aarch64", version="1.2.3", include_version=True
            ),
            "phone-slider-v1.2.3-linux-arm64",
        )

        win_path = build_exe.expected_binary_path(
            Path("dist"), "phone-slider-windows-x86_64", platform_name="win32", onefile=True
        )
        self.assertEqual(win_path, Path("dist/phone-slider-windows-x86_64.exe"))

        lin_path = build_exe.expected_binary_path(
            Path("dist"), "phone-slider-linux-x86_64", platform_name="linux", onefile=False
        )
        self.assertEqual(lin_path, Path("dist/phone-slider-linux-x86_64/phone-slider-linux-x86_64"))

    def test_build_pyinstaller_args_windows_and_linux_with_optional_extras(self) -> None:
        fake_find = lambda mod: object() if mod in ("tkinter", "PIL", "qrcode", "pystray") else None  # noqa: E731
        win_args = build_exe.build_pyinstaller_args(
            stem="phone-slider-windows-x86_64",
            platform_name="win32",
            icon_path=Path("build/icon.ico"),
            find_spec=fake_find,
            has_dist_metadata=True,
        )
        joined = " ".join(win_args)
        self.assertIn("--onefile", win_args)
        self.assertIn("--console", win_args)
        self.assertIn("--copy-metadata", win_args)
        self.assertIn(";phone_slider/web", joined)
        self.assertIn("PIL.Image", win_args)
        self.assertIn("pystray", win_args)
        self.assertIn("--collect-submodules", win_args)
        self.assertIn("--icon", win_args)

        lin_minimal = build_exe.build_pyinstaller_args(
            stem="phone-slider-linux-x86_64",
            platform_name="linux",
            include_optional=False,
            find_spec=fake_find,
            has_dist_metadata=False,
        )
        self.assertIn(f"{ROOT_DIR / 'src' / 'phone_slider' / 'web'}:phone_slider/web", lin_minimal)
        self.assertNotIn("pystray", lin_minimal)
        self.assertNotIn("--copy-metadata", lin_minimal)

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
            web_dir = bundle_dir / "phone_slider" / "web"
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
