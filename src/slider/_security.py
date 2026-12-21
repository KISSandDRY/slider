"""Shared security, sanitization, constant-time auth, and private-file helpers."""

from __future__ import annotations

import contextlib
from http.cookies import SimpleCookie
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
from typing import Any

# Matches ANSI/VT100 CSI, OSC, DCS, APC, PM, SOS, and 2-byte ESC sequences (7-bit & 8-bit C1).
_TERM_ESCAPE_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC ... BEL or ST
    r"|\x1b[PX^_][^\x1b]*\x1b\\"  # DCS / SOS / PM / APC ... ST
    r"|\x1b\[[0-?]*[ -/]*[@-~]"  # CSI (including private ?/> params)
    r"|\x1b[@-Z\\-_]"  # 2-byte ESC sequences
    r"|\x9b[0-?]*[ -/]*[@-~]"  # 8-bit C1 CSI
    r"|\x9d[^\x07\x9c]*(?:\x07|\x9c)"  # 8-bit C1 OSC
)
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")

# Shared input-validation bounds across HTTP and WebSocket handlers.
MAX_MOUSE_DELTA = 500
MAX_SCROLL_DELTA = 20
MAX_TYPE_TEXT_LEN = 1000


def const_eq(left: str, right: str) -> bool:
    """Constant-time string comparison safe for arbitrary UTF-8 (non-ASCII) inputs."""
    return secrets.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def extract_cookie_value(cookie_header: str, *names: str) -> str:
    """Return the first matching cookie value from *cookie_header* for *names*."""
    if not cookie_header or not names:
        return ""
    jar: SimpleCookie = SimpleCookie()
    with contextlib.suppress(Exception):
        jar.load(cookie_header)
    for name in names:
        morsel = jar.get(name)
        if morsel is not None and morsel.value:
            return morsel.value
    return ""


def sanitize_terminal_text(text: str) -> str:
    """Strip ANSI/OSC/CSI escape sequences and replace C0/C1 control chars with spaces."""
    if not text:
        return ""
    cleaned = _TERM_ESCAPE_RE.sub("", text)
    cleaned = _CTRL_CHARS_RE.sub(" ", cleaned)
    return cleaned


def mask_token_in_text(text: str, token: str) -> str:
    """Replace any occurrences of ``/<token>`` (and bare long tokens) in *text*."""
    if not text or not token:
        return text
    masked = text.replace(f"/{token}", "/<token>")
    if len(token) >= 8 and token in masked:
        masked = masked.replace(token, "<token>")
    return masked


class TokenRedactingFilter(logging.Filter):
    """Logging filter that masks ``/<token>`` in log messages and format args."""

    def __init__(self, token: str = "") -> None:
        super().__init__()
        self._token = token

    def set_token(self, token: str) -> None:
        self._token = token

    def filter(self, record: logging.LogRecord) -> bool:
        token = self._token
        if not token:
            return True
        if isinstance(record.msg, str) and token in record.msg:
            record.msg = mask_token_in_text(record.msg, token)
        args = record.args
        if isinstance(args, tuple):
            if any(isinstance(item, str) and token in item for item in args):
                record.args = tuple(
                    mask_token_in_text(item, token) if isinstance(item, str) else item for item in args
                )
        elif isinstance(args, dict):
            if any(isinstance(val, str) and token in val for val in args.values()):
                record.args = {
                    k: (mask_token_in_text(val, token) if isinstance(val, str) else val)
                    for k, val in args.items()
                }
        elif isinstance(args, str) and token in args:
            record.args = mask_token_in_text(args, token)
        return True


def format_host_for_url(host: str) -> str:
    """Bracket IPv6 literals cleanly for HTTP/HTTPS URLs."""
    cleaned = host.strip()
    if ":" in cleaned and not (cleaned.startswith("[") and cleaned.endswith("]")):
        return f"[{cleaned}]"
    return cleaned


def atomic_write_text(path: Path, text: str) -> None:
    """Atomically write UTF-8 *text* to *path* using a sibling temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            fp.write(text)
        os.replace(tmp_path, path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_private_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write *payload* as JSON to *path* with owner-only (0o600) permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        with contextlib.suppress(OSError):
            os.chmod(path.parent, 0o700)
    raw = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        if sys.platform != "win32":
            with contextlib.suppress(OSError):
                os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            fp.write(raw)
        os.replace(tmp_path, path)
        if sys.platform != "win32":
            with contextlib.suppress(OSError):
                os.chmod(path, 0o600)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
