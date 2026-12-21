#!/usr/bin/env python3
"""Verify that public CLI flags in ``slider.cli_args`` stay synchronized with ``README.md``."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from slider.cli_args import build_parser  # noqa: E402

# Flags intentionally internal or standard argparse meta-flags.
IGNORED_FLAGS = frozenset({"-h", "--help"})
DOC_FLAG_RE = re.compile(r"(?<![A-Za-z0-9_-])(--[a-z][a-z0-9-]+)(?![A-Za-z0-9_-])")


def collect_parser_long_flags() -> set[str]:
    parser = build_parser()
    flags: set[str] = set()
    for action in parser._actions:
        if action.help == argparse.SUPPRESS:
            continue
        for opt in action.option_strings:
            if opt.startswith("--") and opt not in IGNORED_FLAGS:
                flags.add(opt)
    return flags


def collect_documented_flags(doc_text: str) -> set[str]:
    return set(DOC_FLAG_RE.findall(doc_text))


def main() -> int:
    readme_path = ROOT / "README.md"
    if not readme_path.is_file():
        print("ERROR: README.md not found.", file=sys.stderr)
        return 1
    doc_text = readme_path.read_text(encoding="utf-8")
    parser_flags = collect_parser_long_flags()
    doc_flags = collect_documented_flags(doc_text)
    missing = sorted(parser_flags - doc_flags)
    if missing:
        print(
            "CLI docs drift detected: the following flags in slider.cli_args are not documented in README.md:",
            file=sys.stderr,
        )
        for flag in missing:
            print(f"  - {flag}", file=sys.stderr)
        return 1
    print(f"CLI docs check passed ({len(parser_flags)} flags verified in README.md).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
