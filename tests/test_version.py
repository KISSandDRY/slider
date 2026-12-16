"""Tests for single-source versioning from pyproject.toml and distribution metadata."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import phone_slider
from phone_slider.cli import main

ROOT_DIR = Path(__file__).resolve().parents[1]


class VersionSyncTests(unittest.TestCase):
    def test_package_version_matches_pyproject_toml(self) -> None:
        with (ROOT_DIR / "pyproject.toml").open("rb") as fp:
            data = tomllib.load(fp)
        toml_version = data["project"]["version"]
        self.assertEqual(phone_slider.__version__, toml_version)
        self.assertRegex(
            phone_slider.__version__,
            r"^\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?$",
        )

    def test_resolve_version_falls_back_to_installed_metadata_when_toml_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_toml = Path(tmp) / "pyproject.toml"
            with patch("phone_slider._dist_version", return_value="2.3.4") as dist_mock:
                self.assertEqual(phone_slider._resolve_version(missing_toml), "2.3.4")
                dist_mock.assert_called_once_with("phone-slider")

    def test_resolve_version_handles_missing_metadata_and_unrelated_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            other_toml = Path(tmp) / "pyproject.toml"
            other_toml.write_text('[project]\nname = "unrelated"\nversion = "9.9.9"\n', encoding="utf-8")
            with patch("phone_slider._dist_version", side_effect=PackageNotFoundError):
                self.assertEqual(phone_slider._resolve_version(other_toml), "0.0.0+unknown")

    def test_cli_version_flag_outputs_synced_version(self) -> None:
        import contextlib
        import io

        out_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf), self.assertRaises(SystemExit) as ctx:
            main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn(phone_slider.__version__, out_buf.getvalue())

    def test_resolve_version_reads_meipass_pyproject_in_frozen_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp)
            (bundle_dir / "pyproject.toml").write_text(
                '[project]\nname = "phone-slider"\nversion = "3.2.1"\n',
                encoding="utf-8",
            )
            fake_src = bundle_dir / "site" / "phone_slider" / "__init__.py"
            fake_src.parent.mkdir(parents=True)
            fake_src.write_text("", encoding="utf-8")
            with (
                patch.object(phone_slider, "__file__", str(fake_src)),
                patch.object(sys, "_MEIPASS", str(bundle_dir), create=True),
            ):
                self.assertEqual(phone_slider._resolve_version(), "3.2.1")


if __name__ == "__main__":
    unittest.main()
