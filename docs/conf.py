"""Sphinx configuration for Slider codebase documentation."""

from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from slider import __version__

project = "Slider"
copyright = "Slider Contributors"
author = "Slider Contributors"
release = __version__
version = __version__

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.napoleon",
    "sphinx.ext.viewcode",
]

autodoc_member_order = "bysource"
autodoc_mock_imports = [
    "PySide6",
    "PIL",
    "pystray",
    "qrcode",
    "cryptography",
    "gi",
]

templates_path = ["_templates"]
exclude_patterns = ["_build", "Thumbs.db", ".DS_Store"]

html_theme = "alabaster"
html_title = f"Slider v{release} Documentation"
