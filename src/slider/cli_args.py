"""CLI argument parser definitions for Slider."""

from __future__ import annotations

import argparse

from . import format_version
from .backends import AVAILABLE_BACKENDS
from .config import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    MODE_ALIASES,
    MODES,
    VALID_ADMIN_MODES,
    VALID_AUTO_TITLE_MODES,
    VALID_JOIN_POLICIES,
    VALID_JUMP_MODES,
)

SUBCOMMANDS: tuple[str, ...] = (
    "status",
    "qr",
    "logs",
    "clients",
    "mode",
    "mute",
    "unmute",
    "kick",
    "ban",
    "unban",
    "policy",
    "unlock",
    "attach",
    "stop",
    "ctl",
    "debug-bundle",
    "config",
    "completions",
    "purge-traces",
)


def build_parser() -> argparse.ArgumentParser:
    """Construct the main Slider CLI argument parser."""
    epilog = (
        "control & diagnostic subcommands:\n"
        "  status | qr | logs [-f] | clients | mode <name> | mute <ip|all> |\n"
        "  unmute <ip|all> | kick <ip> | ban <ip> | unban <ip> | policy <allow|viewer|muted|reject> |\n"
        "  unlock | attach | stop | debug-bundle [-o path.zip] | purge-traces |\n"
        "  config <show|list|lint|migrate> [file] | completions <bash|zsh|fish|powershell|install>"
    )
    parser = argparse.ArgumentParser(
        prog="slider",
        description="Turn your phone into a secure Wi-Fi remote control for presentations, media, and shortcuts.",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {format_version()}")
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="Run environment diagnostics (OS, display server, input backend, firewall, QR) and exit.",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output (with --doctor).",
    )
    parser.add_argument("-c", "--config", help="Path to a custom TOML or JSON config file.")
    parser.add_argument(
        "-m",
        "--mode",
        choices=sorted({*MODES, *MODE_ALIASES}),
        default=None,
        help="Built-in layout mode (default: presentation; 'remote' includes touchpad, keyboard, and media/remote controls).",
    )
    parser.add_argument(
        "--deck",
        default=None,
        help="Optional .pptx, .odp, or .pdf slide deck for slide count, titles, and overview thumbnails.",
    )
    parser.add_argument(
        "--slide",
        type=int,
        default=None,
        help="Initial current slide number (default: 1).",
    )
    parser.add_argument(
        "--monitor",
        default=None,
        help="Target display monitor for live previews and screen overlays (auto, primary, or monitor name/index).",
    )
    parser.add_argument(
        "--jump-mode",
        choices=sorted(VALID_JUMP_MODES),
        default=None,
        help="How jumping to slide N works: digits_enter (PowerPoint/Impress/Slides) or relative_steps (PDF viewers).",
    )
    parser.add_argument(
        "--no-preview",
        action="store_true",
        default=None,
        help="Disable live active-window slide preview capture in the phone UI.",
    )
    parser.add_argument(
        "--no-overlay",
        action="store_true",
        default=None,
        help="Disable native click-through desktop laser/paint overlay window (web canvas remains active).",
    )
    parser.add_argument(
        "--rehearsal",
        action="store_true",
        default=None,
        help="Enable presentation rehearsal mode (per-slide timing and pacing analytics).",
    )
    parser.add_argument(
        "--target-minutes",
        type=float,
        default=None,
        help="Optional target presentation duration in minutes for rehearsal pacing (0.5..360).",
    )
    parser.add_argument(
        "--qa",
        action="store_true",
        default=None,
        help="Enable live audience Q&A inbox (allows even muted audience phones to submit & upvote questions).",
    )
    parser.add_argument(
        "--mdns",
        action="store_true",
        default=None,
        help="Enable built-in mDNS (slider.local) LAN discovery responder (off by default).",
    )
    parser.add_argument(
        "--no-mdns",
        action="store_true",
        default=None,
        help="Explicitly disable built-in mDNS (slider.local) LAN discovery responder.",
    )
    parser.add_argument(
        "--mdns-name",
        default=None,
        help="Custom mDNS hostname label (default: slider -> slider.local).",
    )
    parser.add_argument(
        "--admin-mode",
        choices=sorted(VALID_ADMIN_MODES),
        default=None,
        help="Admin Console access mode: 'first' (default: host + first device to join) or 'password' (unlock /<token>/admin via --admin-password).",
    )
    parser.add_argument(
        "--join-policy",
        choices=sorted(VALID_JOIN_POLICIES),
        default=None,
        help="Default policy for new LAN clients: allow (default), viewer, muted, or reject.",
    )
    parser.add_argument(
        "--trust-proxy",
        action="append",
        default=None,
        help="Trusted reverse-proxy IP allowed to supply X-Forwarded-Proto/Host headers (repeatable).",
    )
    parser.add_argument(
        "--webhook",
        action="append",
        default=None,
        help="Outgoing HTTP/HTTPS webhook URL to receive HMAC-SHA256 signed session events (repeatable).",
    )
    parser.add_argument(
        "--webhook-secret",
        default=None,
        help="Shared secret used to sign outgoing webhooks and verify /api/v1/local/* HMAC-SHA256 requests.",
    )
    parser.add_argument(
        "--trust-store",
        default=None,
        help="Optional path to persistent trusted-MAC JSON store.",
    )
    parser.add_argument(
        "--no-trust-store",
        action="store_true",
        default=None,
        help="Disable persistent local MAC trust store.",
    )
    parser.add_argument(
        "--admin-password",
        default=None,
        help="Preset password required to unlock the /<token>/admin console (automatically sets --admin-mode password).",
    )
    parser.add_argument(
        "--join-pin",
        default=None,
        help="Require a 4-8 character PIN after scanning the QR code (with per-IP exponential backoff).",
    )
    parser.add_argument(
        "--require-pin",
        action="store_true",
        default=False,
        help="Auto-generate a random 6-digit Join PIN required after scanning the QR code.",
    )
    parser.add_argument(
        "--transfer-password",
        default=None,
        help="Optional password required when accepting an Admin role transfer in automatic mode.",
    )
    parser.add_argument(
        "--transfer-timeout",
        type=int,
        default=None,
        help="Timeout in seconds for a client to accept an Admin role transfer (default: 20).",
    )
    parser.add_argument(
        "--tls",
        action="store_true",
        default=None,
        help="Require HTTPS/WSS encryption on the LAN (enabled by default via persistent Local LAN CA).",
    )
    parser.add_argument(
        "--no-tls",
        action="store_true",
        default=None,
        help="Disable HTTPS/WSS encryption and serve plain HTTP/WS on the LAN.",
    )
    parser.add_argument(
        "--tls-cert",
        default=None,
        help="Path to an existing PEM TLS certificate chain (e.g. Let's Encrypt fullchain.pem or mkcert cert).",
    )
    parser.add_argument(
        "--tls-key",
        default=None,
        help="Path to the private key PEM matching --tls-cert.",
    )
    parser.add_argument(
        "--host",
        default=None,
        help=f"Bind address (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"Listen port, or 0 for an ephemeral port (default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--random-port",
        action="store_true",
        default=None,
        help="Bind to a randomized unused high TCP port instead of the default port.",
    )
    parser.add_argument(
        "-b",
        "--backend",
        choices=AVAILABLE_BACKENDS,
        default=None,
        help="Input backend to use (default: auto).",
    )
    parser.add_argument("--title", default=None, help="Custom remote title shown in the browser.")
    parser.add_argument(
        "--auto-title",
        dest="auto_title_mode",
        choices=sorted(VALID_AUTO_TITLE_MODES),
        default=None,
        help="Automatically update browser tab title from active deck/slide: off (default), deck, slide, or auto.",
    )
    parser.add_argument("--token", default=None, help="Custom URL secret token (default: random).")
    parser.add_argument(
        "--no-ip-lock",
        action="store_true",
        default=None,
        help="Allow multiple devices on the network to use the token URL.",
    )
    parser.add_argument(
        "--no-auto-daemon",
        action="store_true",
        default=None,
        help="Do not auto-start backend helper daemons (e.g. ydotoold); connect only to an existing system interface.",
    )
    parser.add_argument(
        "--no-qr",
        action="store_true",
        help="Do not print a terminal QR code on startup.",
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        help="Launch the PySide6 (Qt 6) Desktop GUI and native Qt system tray (requires slider[gui]).",
    )
    parser.add_argument(
        "--no-gui",
        action="store_true",
        help="Force terminal/CLI mode even when launched outside a terminal (disables automatic GUI startup).",
    )
    parser.add_argument(
        "--purge-on-exit",
        action="store_true",
        default=None,
        help="Automatically wipe Q&A, logs, and ink strokes when the Slider session ends.",
    )
    parser.add_argument(
        "--zero-trace",
        dest="zero_trace",
        action="store_true",
        default=None,
        help="Public-computer zero-trace mode: disable disk caches, session files, persistent TLS CA, trust store, and log spools, and wipe all session data on exit.",
    )
    parser.add_argument(
        "-d",
        "--background",
        action="store_true",
        help="Run Slider detached in the background (with --gui, starts daemon quietly and attaches the GUI).",
    )
    parser.add_argument(
        "--tui",
        action="store_true",
        help="Force the interactive terminal UI (Info/QR, Live Logs, Clients, and Controls).",
    )
    parser.add_argument(
        "--_daemon-child", dest="daemon_child", action="store_true", help=argparse.SUPPRESS
    )
    parser.add_argument(
        "--no-firewall-check",
        action="store_true",
        help="Skip automatic firewall port opening and firewall checks on startup.",
    )
    parser.add_argument(
        "--log-level",
        choices=("debug", "info", "warning", "error"),
        default=None,
        help="Set logging verbosity (default: info).",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="Optional path to append structured diagnostic logs.",
    )
    parser.add_argument(
        "--trace-events",
        action="store_true",
        help="Log structured SSE event publishes and WebSocket frame traffic on the slider.trace logger.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Shortcut for '--log-level debug'.",
    )
    return parser
