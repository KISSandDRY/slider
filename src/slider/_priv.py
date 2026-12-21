"""Shared privilege-elevation helpers for firewall and hotspot operations."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import os
import subprocess
import sys
from typing import Literal

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]
PrivilegeMode = Literal["direct", "native_polkit", "pkexec", "sudo"]


def is_privileged(
    platform: str,
    *,
    is_root_override: bool | None = None,
) -> bool:
    """Return True if the current process already holds root / Windows Admin rights."""
    if is_root_override is not None:
        return is_root_override
    if platform == "win32":
        if sys.platform != "win32":
            return False
        try:
            import ctypes

            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except (AttributeError, ImportError, OSError):
            return False
    return hasattr(os, "geteuid") and os.geteuid() == 0


def select_privilege_mode(
    *,
    platform: str,
    which: Callable[[str], str | None],
    uses_native_polkit: bool = False,
    is_root_override: bool | None = None,
    has_gui_override: bool | None = None,
    has_tty_override: bool | None = None,
) -> PrivilegeMode | None:
    """Choose how to invoke an elevated OS command without hanging non-interactively."""
    if is_privileged(platform, is_root_override=is_root_override):
        return "direct"
    if platform == "win32":
        return None

    has_gui = (
        has_gui_override
        if has_gui_override is not None
        else bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    )
    if uses_native_polkit and has_gui:
        return "native_polkit"
    if has_gui and which("pkexec"):
        return "pkexec"

    has_tty = has_tty_override if has_tty_override is not None else sys.stdin.isatty()
    if has_tty and which("sudo"):
        return "sudo"
    return None


def run_privileged_command(
    base_cmd: Sequence[str],
    mode: PrivilegeMode,
    *,
    which: Callable[[str], str | None],
    run: CommandRunner,
    gui_timeout: float = 120.0,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run *base_cmd* under the selected privilege elevation mode."""
    cmd = list(base_cmd)
    if mode == "pkexec":
        pkexec = which("pkexec")
        if not pkexec:
            raise FileNotFoundError("Privilege helper 'pkexec' not found in PATH.")
        cmd = [pkexec, *cmd]
    elif mode == "sudo":
        sudo = which("sudo")
        if not sudo:
            raise FileNotFoundError("Privilege helper 'sudo' not found in PATH.")
        cmd = [sudo, *cmd]

    interactive_tty = mode == "sudo"
    timeout = None if interactive_tty else (15.0 if mode == "direct" else gui_timeout)
    kwargs: dict[str, object] = {"timeout": timeout, "check": False}
    if input_text is not None:
        kwargs["input"] = input_text
        kwargs["text"] = True
        if not interactive_tty:
            kwargs["capture_output"] = True
    elif not interactive_tty:
        kwargs["stdin"] = subprocess.DEVNULL
        kwargs["capture_output"] = True
        kwargs["text"] = True
    return run(cmd, **kwargs)
