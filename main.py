#!/usr/bin/env python3
"""Backwards-compatible launcher for running Slider directly from the repo root."""

from __future__ import annotations

from pathlib import Path
import sys

_SRC_DIR = Path(__file__).resolve().parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from slider.cli import main  # noqa: E402

if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except Exception as exc:
        print(f"Slider startup error ({type(exc).__name__}): {exc}", file=sys.stderr)
        print("Hint: Run `python main.py --doctor` for environment diagnostics.", file=sys.stderr)
        raise SystemExit(1) from None
