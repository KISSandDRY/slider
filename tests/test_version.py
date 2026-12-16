"""Tests for single-source versioning from pyproject.toml and distribution metadata."""

from __future__ import annotations

import contextlib
from importlib.metadata import PackageNotFoundError
import io
import json
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.build_exe import build_pyinstaller_args

import slider
from slider.cli import main

ROOT_DIR = Path(__file__).resolve().parents[1]


class VersionSyncTests(unittest.TestCase):
    def test_package_version_matches_pyproject_toml(self) -> None:
        with (ROOT_DIR / "pyproject.toml").open("rb") as fp:
            data = tomllib.load(fp)
        toml_version = data["project"]["version"]
        self.assertEqual(slider.__version__, toml_version)
        self.assertRegex(
            slider.__version__,
            r"^\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?$",
        )

    def test_resolve_version_falls_back_to_installed_metadata_when_toml_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_toml = Path(tmp) / "pyproject.toml"
            with patch("slider._dist_version", return_value="2.3.4") as dist_mock:
                self.assertEqual(slider._resolve_version(missing_toml), "2.3.4")
                dist_mock.assert_called_once_with("slider")

    def test_resolve_version_handles_missing_metadata_and_unrelated_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            other_toml = Path(tmp) / "pyproject.toml"
            other_toml.write_text('[project]\nname = "unrelated"\nversion = "9.9.9"\n', encoding="utf-8")
            with patch("slider._dist_version", side_effect=PackageNotFoundError):
                self.assertEqual(slider._resolve_version(other_toml), "0.0.0+unknown")

    def test_cli_version_flag_outputs_synced_version_and_commit(self) -> None:
        out_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf), self.assertRaises(SystemExit) as ctx:
            main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        text = out_buf.getvalue().strip()
        self.assertIn(slider.__version__, text)
        self.assertRegex(slider.__commit__, r"^[0-9a-f]{7}$")
        self.assertEqual(text, f"slider {slider.format_version()}")

    def test_format_version_with_and_without_commit(self) -> None:
        self.assertEqual(slider.format_version("1.2.3", "abcdef0"), "1.2.3 (abcdef0)")
        self.assertEqual(slider.format_version("1.2.3", ""), "1.2.3")

    def test_read_git_head_commit_loose_detached_packed_and_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            git_dir = repo / ".git"
            (git_dir / "refs" / "heads").mkdir(parents=True)

            # Loose ref
            (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            (git_dir / "refs" / "heads" / "main").write_text(
                "0123456789abcdef0123456789abcdef01234567\n", encoding="utf-8"
            )
            self.assertEqual(slider._read_git_head_commit(repo), "0123456")

            # Detached HEAD
            (git_dir / "HEAD").write_text("fedcba9876543210fedcba9876543210fedcba98\n", encoding="utf-8")
            self.assertEqual(slider._read_git_head_commit(repo), "fedcba9")

            # Packed refs fallback
            (git_dir / "HEAD").write_text("ref: refs/heads/release\n", encoding="utf-8")
            (git_dir / "packed-refs").write_text(
                "# comment\naabbccd11223344556677889900aabbccddee112 refs/heads/release\n",
                encoding="utf-8",
            )
            self.assertEqual(slider._read_git_head_commit(repo), "aabbccd")

            # Linked worktree with gitdir + commondir
            wt_root = Path(tmp) / "worktree"
            wt_root.mkdir()
            wt_git = git_dir / "worktrees" / "wt1"
            wt_git.mkdir(parents=True)
            (wt_root / ".git").write_text(f"gitdir: {wt_git}\n", encoding="utf-8")
            (wt_git / "commondir").write_text("../..\n", encoding="utf-8")
            (wt_git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            self.assertEqual(slider._read_git_head_commit(wt_root), "0123456")

    def test_resolve_commit_reads_stamped_build_info_in_frozen_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp)
            (bundle_dir / "_build_info.json").write_text(
                json.dumps({"commit": "99aa88bbccdd"}), encoding="utf-8"
            )
            fake_src = bundle_dir / "site" / "slider" / "__init__.py"
            fake_src.parent.mkdir(parents=True)
            fake_src.write_text("", encoding="utf-8")
            with (
                patch.object(slider, "__file__", str(fake_src)),
                patch.object(sys, "_MEIPASS", str(bundle_dir), create=True),
            ):
                self.assertEqual(slider._resolve_commit(bundle_dir), "99aa88b")

    def test_build_pyinstaller_args_includes_stamped_build_info(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stamp = Path(tmp) / "_build_info.json"
            stamp.write_text('{"commit": "1234567"}\n', encoding="utf-8")
            args = build_pyinstaller_args(
                repo_root=ROOT_DIR, stem="slider", platform_name="linux", build_info_path=stamp
            )
            self.assertIn(f"{stamp}:.", args)

    def test_resolve_version_reads_meipass_pyproject_in_frozen_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp)
            (bundle_dir / "pyproject.toml").write_text(
                '[project]\nname = "slider"\nversion = "3.2.1"\n',
                encoding="utf-8",
            )
            fake_src = bundle_dir / "site" / "slider" / "__init__.py"
            fake_src.parent.mkdir(parents=True)
            fake_src.write_text("", encoding="utf-8")
            with (
                patch.object(slider, "__file__", str(fake_src)),
                patch.object(sys, "_MEIPASS", str(bundle_dir), create=True),
            ):
                self.assertEqual(slider._resolve_version(), "3.2.1")


if __name__ == "__main__":
    unittest.main()
