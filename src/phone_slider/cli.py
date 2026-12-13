"""Command-line interface and runtime orchestration for Phone Slider."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import logging
import signal
import sys
import threading

from . import __version__
from .backends import AVAILABLE_BACKENDS, BackendError, create_backend
from .config import DEFAULT_HOST, DEFAULT_PORT, PROFILES, ConfigError, build_config
from .firewall import detect_firewall_advice
from .network import detect_local_ip, render_terminal_qr
from .server import create_server


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="phone-slider",
        description="Turn your phone into a secure Wi-Fi remote control for presentations, media, and shortcuts.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-c", "--config", help="Path to a custom TOML or JSON config file.")
    parser.add_argument(
        "-p",
        "--profile",
        choices=sorted(PROFILES),
        default=None,
        help="Built-in remote layout profile (default: presentation).",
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
        "-b",
        "--backend",
        choices=AVAILABLE_BACKENDS,
        default=None,
        help="Input backend to use (default: auto).",
    )
    parser.add_argument("--title", default=None, help="Custom remote title shown in the browser.")
    parser.add_argument("--token", default=None, help="Custom URL secret token (default: random).")
    parser.add_argument(
        "--no-ip-lock",
        action="store_true",
        default=None,
        help="Allow multiple devices on the network to use the token URL.",
    )
    parser.add_argument(
        "--no-ydotoold",
        action="store_true",
        default=None,
        help="Do not auto-start ydotoold on Linux; require an existing daemon.",
    )
    parser.add_argument(
        "--no-qr",
        action="store_true",
        help="Do not print a terminal QR code on startup.",
    )
    parser.add_argument(
        "--no-firewall-check",
        action="store_true",
        help="Skip checking firewalld / Windows firewall status on startup.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def _configure_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)

    try:
        config = build_config(
            config_path=args.config,
            host=args.host,
            port=args.port,
            token=args.token,
            lock_ip=False if args.no_ip_lock else None,
            title=args.title,
            profile=args.profile,
            backend=args.backend,
            auto_ydotoold=False if args.no_ydotoold else None,
        )
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    try:
        backend = create_backend(config.backend, auto_ydotoold=config.auto_ydotoold)
        backend.start()
    except BackendError as exc:
        print(f"Backend error: {exc}", file=sys.stderr)
        return 1

    try:
        server = create_server(
            config,
            backend,
            on_client_locked=lambda ip: print(f"[SECURE] Remote locked to device IP: {ip}"),
        )
    except OSError as exc:
        backend.stop()
        print(f"Failed to bind server on {config.host}:{config.port}: {exc}", file=sys.stderr)
        return 1

    actual_port = server.server_address[1]
    display_ip = detect_local_ip() if config.host in ("0.0.0.0", "::", "") else config.host
    url = f"http://{display_ip}:{actual_port}/{config.token}/"

    print("=" * 56)
    print(f"Phone Slider v{__version__} | Profile: {config.profile} | Backend: {backend.name}")
    print("=" * 56)
    print("Open this URL on your phone:")
    print(f"  {url}")
    if config.lock_ip:
        print("Security: URL token + automatic lock to first connected IP.")
    else:
        print("Security: URL token only (--no-ip-lock enabled).")

    if not args.no_qr:
        qr = render_terminal_qr(url)
        if qr:
            print("\nScan QR code:")
            print(qr)

    print("\nWaiting for connection... Press Ctrl+C to stop.", flush=True)

    if not args.no_firewall_check:
        def _print_firewall_notice() -> None:
            advice = detect_firewall_advice(config.host, actual_port)
            if advice is not None:
                print(f"\n{advice.message}\n", flush=True)

        threading.Thread(target=_print_firewall_notice, daemon=True).start()

    def _handle_sigterm(signum: int, frame: object) -> None:
        raise KeyboardInterrupt

    previous_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Phone Slider...")
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
        server.shutdown()
        server.server_close()
        backend.stop()

    return 0
