"""Tests for CLI argument parsing, diagnostics, and logging."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.cli import main  # noqa: E402


class CliTests(unittest.TestCase):
    def test_doctor_mode_runs_cleanly(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["--doctor", "--host", "127.0.0.1"])
        self.assertEqual(rc, 0)
        output = buf.getvalue()
        self.assertIn("Diagnostics", output)
        self.assertIn("LAN IP:", output)
        self.assertIn("Auto backend:", output)

    def test_log_file_and_invalid_config_return_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "slider.log"
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                rc = main(["--config", str(Path(tmp) / "missing.toml"), "--log-file", str(log_path)])
            self.assertEqual(rc, 2)
            self.assertTrue(log_path.exists())
            self.assertIn("Configuration error", log_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
