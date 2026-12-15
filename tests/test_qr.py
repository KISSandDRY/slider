"""Tests for built-in pure-Python QR code generation and terminal rendering."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.network import render_terminal_qr
from phone_slider.qr import encode_qr_matrix, format_qr_svg, format_qr_terminal


class QrTests(unittest.TestCase):
    def test_builtin_qr_matrix_dimensions_across_versions(self) -> None:
        # Version 1 (21x21) up to Version 9 (53x53)
        self.assertEqual(len(encode_qr_matrix("http://a.io")), 21)
        self.assertEqual(len(encode_qr_matrix("http://192.168.0.1/abc")), 25)
        self.assertEqual(len(encode_qr_matrix("http://192.168.0.111:41458/token123/")), 29)
        self.assertEqual(len(encode_qr_matrix("x" * 112)), 45)
        self.assertEqual(len(encode_qr_matrix("x" * 200)), 53)

    def test_qr_payload_too_long_raises(self) -> None:
        with self.assertRaises(ValueError):
            encode_qr_matrix("x" * 300)

    def test_ascii_fallback_for_non_utf8_terminals(self) -> None:
        matrix = encode_qr_matrix("http://192.168.0.111:41458/abc/")
        ascii_qr = format_qr_terminal(matrix, border=1, unicode_blocks=False)
        self.assertTrue(all(ch in ("#", " ", "\n") for ch in ascii_qr))

        with patch("phone_slider.network.sys.stdout") as fake_stdout:
            fake_stdout.encoding = "cp1251"
            rendered = render_terminal_qr("http://192.168.0.111:41458/abc/")
        self.assertIsNotNone(rendered)
        assert rendered is not None
        rendered.encode("cp1251")  # Must not raise UnicodeEncodeError on legacy Windows CMD

    @unittest.skipUnless(shutil.which("zbarimg"), "zbarimg not installed")
    def test_qr_decodes_with_zbarimg_across_versions(self) -> None:
        samples = [
            "http://a.io",
            "http://192.168.0.111:41458/abc",
            "http://192.168.0.111:41458/aBcDeFgHiJkLmNoPqRsTuV/",
            "http://192.168.1.50:41458/" + ("a" * 85),
            "http://192.168.1.50:41458/" + ("b" * 185),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for idx, text in enumerate(samples):
                matrix = encode_qr_matrix(text)
                size = len(matrix)
                scale, border = 4, 4
                width = (size + 2 * border) * scale
                lines = ["P1", f"{width} {width}"]
                for r in range(-border, size + border):
                    row_bits = [
                        "1" if (0 <= r < size and 0 <= c < size and matrix[r][c]) else "0"
                        for c in range(-border, size + border)
                        for _ in range(scale)
                    ]
                    lines.extend([" ".join(row_bits)] * scale)
                pbm = Path(tmp) / f"qr_{idx}.pbm"
                pbm.write_text("\n".join(lines), encoding="ascii")
                decoded = subprocess.check_output(
                    ["zbarimg", "--raw", "-q", str(pbm)],
                    text=True,
                ).strip()
                self.assertEqual(decoded, text)

    def test_format_qr_svg_produces_valid_svg(self) -> None:
        import xml.etree.ElementTree as ET

        matrix = encode_qr_matrix("https://192.168.0.111:41458/tok/")
        svg = format_qr_svg(matrix)
        self.assertIn("<path ", svg)
        root = ET.fromstring(svg)
        self.assertTrue(root.tag.endswith("svg"))
        expected_dim = len(matrix) + 4
        self.assertEqual(root.attrib["viewBox"], f"0 0 {expected_dim} {expected_dim}")


if __name__ == "__main__":
    unittest.main()
