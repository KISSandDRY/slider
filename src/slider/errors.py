"""Clean user-facing error types, schema guards, and recovery guidance for Slider."""

from __future__ import annotations

import logging
import sys
from typing import Any

logger = logging.getLogger(__name__)


class SliderError(Exception):
    """Base domain exception that carries a clean user message and optional recovery hint."""

    def __init__(self, message: str, *, hint: str = "") -> None:
        super().__init__(message)
        self.user_message = message
        self.hint = hint


class SchemaVersionError(SliderError):
    """Raised when a session file, config, trust store, or report uses an unsupported schema."""

    def __init__(
        self,
        artifact: str,
        found_version: Any,
        supported_version: int,
        *,
        hint: str = "",
    ) -> None:
        default_hint = (
            f"Upgrade Slider to a newer version to open this {artifact}, or migrate/recreate it."
        )
        super().__init__(
            f"Unsupported {artifact} schema version {found_version!r} "
            f"(this version of Slider supports up to v{supported_version}).",
            hint=hint or default_hint,
        )
        self.artifact = artifact
        self.found_version = found_version
        self.supported_version = supported_version


RECOVERY_STEPS: tuple[dict[str, str], ...] = (
    {
        "title": "Phone cannot connect or page times out",
        "detail": (
            "Confirm both devices are on the same Wi-Fi (or connect your laptop to your phone's hotspot). "
            "Check your firewall or run `slider --doctor` to see the exact temporary port command."
        ),
    },
    {
        "title": "Slides or keys do not respond",
        "detail": (
            "Click once inside your presentation window (or tap 'Return to deck' on your phone). "
            "On Linux Wayland, run `slider --doctor` to verify `/dev/uinput` and `ydotoold`."
        ),
    },
    {
        "title": "Self-signed HTTPS (--tls) certificate warning",
        "detail": (
            "Verify the SHA-256 fingerprint shown in Slider against your phone browser, then accept "
            "the temporary LAN certificate (or pass `--tls-cert` / `--tls-key` from mkcert)."
        ),
    },
    {
        "title": "Locked out by IP lock, PIN, or mute",
        "detail": (
            "Open the host Admin Console (`http://127.0.0.1:<port>/<token>/admin`), run "
            "`slider unlock` / `slider unmute all` from the terminal, or restart Slider."
        ),
    },
    {
        "title": "Still stuck? Export a sanitized bug report",
        "detail": (
            "Run `slider debug-bundle` (or click 'Export Diagnostics (.zip)' in the Desktop GUI / "
            "Admin Console). Tokens, passwords, and Q&A client IDs are automatically redacted."
        ),
    },
)


def format_recovery_guide_text() -> str:
    """Render the concise 'What to do if stuck' checklist as plain text."""
    lines = ["Slider — What To Do If Stuck", "=" * 32, ""]
    for idx, step in enumerate(RECOVERY_STEPS, start=1):
        lines.append(f"{idx}. {step['title']}")
        lines.append(f"   {step['detail']}")
        lines.append("")
    lines.append("Quick diagnostics:  slider --doctor")
    lines.append("Sanitized report:   slider debug-bundle")
    return "\n".join(lines).rstrip() + "\n"


def format_user_error(exc: BaseException, *, verbose: bool = False) -> str:
    """Convert any exception into a concise, actionable user-facing error message."""
    if isinstance(exc, SliderError):
        msg = exc.user_message
        hint = exc.hint
    elif isinstance(exc, PermissionError):
        msg = f"Permission denied: {exc}"
        hint = "Check file/device permissions or run `slider --doctor` for environment diagnostics."
    elif isinstance(exc, FileNotFoundError):
        msg = f"File not found: {exc}"
        hint = "Verify the path exists and try again."
    elif isinstance(exc, OSError):
        msg = f"System/network error: {exc}"
        hint = "Check if the port is already in use (`slider --random-port`) or run `slider --doctor`."
    else:
        detail = str(exc).strip() or type(exc).__name__
        msg = f"Unexpected error ({type(exc).__name__}): {detail}"
        hint = (
            "Run `slider --doctor` or `slider debug-bundle` to collect a sanitized bug report. "
            "Re-run with `--verbose` to inspect the full technical traceback."
        )

    lines = [f"Slider error: {msg}"]
    if hint:
        lines.append(f"Hint: {hint}")
    if verbose:
        lines.append("(Full traceback logged because --verbose / debug logging is enabled.)")
    return "\n".join(lines)


def report_unexpected_error(
    exc: BaseException,
    *,
    verbose: bool = False,
    stream: Any = None,
) -> None:
    """Log the full exception details and print a clean user-facing notice without crashing raw."""
    logger.debug("Unhandled exception captured by global error boundary", exc_info=exc)
    out = stream if stream is not None else sys.stderr
    print(format_user_error(exc, verbose=verbose), file=out)
