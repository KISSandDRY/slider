"""Command-line interface, diagnostics, and runtime orchestration for Phone Slider."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import contextlib
import importlib.util
import logging
import os
from pathlib import Path
import platform
import shutil
import signal
import sys
import threading

from . import __version__
from .backends import AVAILABLE_BACKENDS, BackendError, create_backend, detect_backend_name
from .backends.linux_ydotool import candidate_ydotool_sockets, is_unix_socket_alive
from .backends.macos import is_macos_accessibility_trusted
from .config import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    PROFILE_ALIASES,
    PROFILES,
    VALID_ADMIN_MODES,
    VALID_JOIN_POLICIES,
    VALID_JUMP_MODES,
    VALID_SCROLL_MODES,
    ConfigError,
    build_config,
)
from .ctl import CONTROL_SUBCOMMANDS, ctl_main, launch_background_server
from .firewall import TemporaryFirewallPort, detect_firewall_advice
from .hotspot import HotspotSession, detect_hotspot_capability, format_wifi_qr_payload
from .log_buffer import LogBufferHandler
from .network import detect_local_ip, render_terminal_qr
from .presentation import DeckError, PresentationDeck, PresentationState, load_deck
from .server import create_server
from .session_file import (
    LocalSessionInfo,
    remove_session_if_pid,
    resolve_loopback_connect_host,
    write_session_file,
)
from .tls import TlsConfig, TlsError, prepare_tls_config
from .tray import detect_tray_capability, run_server_with_tray
from .trust_store import TrustStore
from .tui import DirectStateSource, run_tui_loop
from .window_info import WindowInspector

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    epilog = (
        "control subcommands (target the running foreground or --background server):\n"
        "  status | qr | logs [-f] | clients | profile <name> | mute <ip|all> |\n"
        "  unmute <ip|all> | ban <ip> | unban <ip> | policy <allow|muted|reject> |\n"
        "  unlock | attach | stop   (or run 'phone-slider ctl --help')"
    )
    parser = argparse.ArgumentParser(
        prog="phone-slider",
        description="Turn your phone into a secure Wi-Fi remote control for presentations, media, and shortcuts.",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="Run environment diagnostics (OS, display server, input backend, firewall, QR) and exit.",
    )
    parser.add_argument("-c", "--config", help="Path to a custom TOML or JSON config file.")
    parser.add_argument(
        "-p",
        "--profile",
        choices=sorted({*PROFILES, *PROFILE_ALIASES}),
        default=None,
        help="Built-in layout profile (default: presentation; 'remote' includes touchpad, keyboard, and media/remote controls).",
    )
    parser.add_argument(
        "--deck",
        default=None,
        help="Optional .pptx, .odp, or .pdf slide deck for slide count, titles, and overview thumbnails.",
    )
    parser.add_argument(
        "--slides",
        type=int,
        default=None,
        help="Optional known total slide count when no --deck is provided.",
    )
    parser.add_argument(
        "--slide",
        type=int,
        default=None,
        help="Initial current slide number (default: 1).",
    )
    parser.add_argument(
        "--jump-mode",
        choices=sorted(VALID_JUMP_MODES),
        default=None,
        help="How jumping to slide N works: digits_enter (PowerPoint/Impress/Slides) or relative_steps (PDF viewers).",
    )
    parser.add_argument(
        "--scroll-mode",
        choices=sorted(VALID_SCROLL_MODES),
        default=None,
        help="Touchpad two-finger scroll direction: natural (default) or regular.",
    )
    parser.add_argument(
        "--no-preview",
        action="store_true",
        default=None,
        help="Disable live active-window slide preview capture in the phone UI.",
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
        help="Default policy for new LAN clients: allow (default), muted, or reject.",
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
        help="Enable HTTPS/WSS encryption on the LAN using an automatic temporary self-signed certificate (via openssl).",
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
        "--tray",
        action="store_true",
        help="Show a desktop system-tray icon (requires phone-slider[tray]) and QR popup window while keeping terminal logs and control active.",
    )
    parser.add_argument(
        "-d",
        "--background",
        action="store_true",
        help="Run Phone Slider detached in the background, print the URL/QR code once, and return to the shell prompt.",
    )
    parser.add_argument(
        "--tui",
        action="store_true",
        help="Force the interactive terminal UI (Info/QR, Live Logs, Clients, and command prompt).",
    )
    parser.add_argument(
        "--no-tui",
        "--plain",
        dest="plain",
        action="store_true",
        help="Use classic scrolling console logs instead of the interactive terminal UI.",
    )
    parser.add_argument(
        "--view",
        choices=("info", "logs", "clients"),
        default="info",
        help="Initial interactive terminal UI view (default: info).",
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
        "--hotspot",
        action="store_true",
        help="Start a temporary Wi-Fi hotspot with internet passthrough (bypasses campus/AP isolation) and stop it on exit.",
    )
    parser.add_argument(
        "--hotspot-ssid",
        default=None,
        help="Custom Wi-Fi SSID when using --hotspot on Linux (default: PhoneSlider-XXXX).",
    )
    parser.add_argument(
        "--hotspot-password",
        default=None,
        help="Custom WPA2 passphrase (>=8 chars) when using --hotspot on Linux (default: random).",
    )
    parser.add_argument(
        "--hotspot-ifname",
        default=None,
        help="Wi-Fi interface name (e.g. wlan0) for --hotspot on Linux.",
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
        "-v",
        "--verbose",
        action="store_true",
        help="Shortcut for '--log-level debug'.",
    )
    return parser


def _configure_logging(
    *,
    level_name: str | None,
    verbose: bool,
    log_file: str | None,
    log_buffer: LogBufferHandler | None = None,
) -> None:
    resolved = "debug" if verbose else (level_name or "info")
    level = getattr(logging, resolved.upper(), logging.INFO)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_file:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
        force=True,
    )
    if log_buffer is not None:
        pkg_logger = logging.getLogger("phone_slider")
        if log_buffer not in pkg_logger.handlers:
            pkg_logger.addHandler(log_buffer)


def run_doctor(*, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> int:
    """Print an environment & readiness diagnostic report."""
    print(f"Phone Slider v{__version__} Diagnostics")
    print("-" * 48)
    print(f"Python:          {platform.python_version()} ({sys.executable})")
    print(f"OS / Platform:   {platform.system()} {platform.release()} ({sys.platform})")
    print(f"LAN IP:          {detect_local_ip()}")

    try:
        auto_backend = detect_backend_name()
    except BackendError as exc:
        auto_backend = f"unavailable ({exc})"
    print(f"Auto backend:    {auto_backend}")

    if sys.platform.startswith("linux"):
        print(f"Session type:    {os.environ.get('XDG_SESSION_TYPE', '<unset>')}")
        print(f"WAYLAND_DISPLAY: {os.environ.get('WAYLAND_DISPLAY', '<unset>')}")
        print(f"DISPLAY:         {os.environ.get('DISPLAY', '<unset>')}")
        for tool in ("ydotool", "ydotoold", "xdotool", "wtype", "wl-copy", "xclip"):
            print(f"Tool {tool:10s}  {shutil.which(tool) or 'not found'}")
        uinput = Path("/dev/uinput")
        uinput_rw = uinput.exists() and os.access(uinput, os.R_OK | os.W_OK)
        print(f"/dev/uinput:     {'accessible (rw)' if uinput_rw else 'missing or no rw permission'}")
        live_sockets = [str(s) for s in candidate_ydotool_sockets() if is_unix_socket_alive(s)]
        print(
            f"ydotoold socket: {', '.join(live_sockets) if live_sockets else 'none active (will auto-start)'}"
        )

    has_qrcode_pkg = importlib.util.find_spec("qrcode") is not None
    has_qrencode = shutil.which("qrencode") is not None
    print(f"QR support:      built-in=True, qrcode={has_qrcode_pkg}, qrencode={has_qrencode}")
    tray_cap = detect_tray_capability()
    print(
        f"Desktop tray:    display={tray_cap.has_display}, pystray={tray_cap.has_pystray}, "
        f"pillow={tray_cap.has_pillow}, tkinter={tray_cap.has_tkinter}"
    )
    openssl_bin = shutil.which("openssl")
    print(f"TLS support:     openssl={openssl_bin or 'not found (pass --tls-cert/--tls-key)'}")

    effective_port = port if port > 0 else DEFAULT_PORT
    advice = detect_firewall_advice(host, effective_port)
    if advice is None:
        print("Firewall:        no blocking firewall detected (or port already open)")
    else:
        print(f"Firewall:        {advice.manager} ({advice.state})")
        print(advice.message)

    hs_cap = detect_hotspot_capability()
    print(f"Hotspot:         {hs_cap.mode} ({hs_cap.summary})")

    inspector = WindowInspector()
    win_source = inspector.detect_source_name()
    win = inspector.get_active_window(force_refresh=True)
    win_desc = (
        f"{win.app_id or '?'} | {win.title}" if win.title or win.app_id else "no active window detected"
    )
    print(f"Window tracker:  {win_source} ({win_desc[:70]})")
    if sys.platform == "darwin":
        print(f"macOS Access.:   {'granted' if is_macos_accessibility_trusted() else 'NOT granted'}")
    if sys.platform.startswith("linux"):
        print(
            f"Live preview:    grim={shutil.which('grim') is not None}, import={shutil.which('import') is not None}"
        )
    elif sys.platform == "win32":
        print("Live preview:    win32 BitBlt/StretchBlt (built-in)")
    elif sys.platform == "darwin":
        print(f"Live preview:    screencapture={shutil.which('screencapture') is not None}")
    print("-" * 48)
    print(
        "Diagnostics complete (no server started). Run without --doctor to start and display the URL + QR code."
    )
    return 0


def _configure_safe_stdio() -> None:
    """Keep console encoding intact while replacing unencodable Unicode chars on legacy consoles."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(AttributeError, ValueError, OSError):
                reconfigure(errors="replace")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    _configure_safe_stdio()
    raw_argv = list(argv) if argv is not None else list(sys.argv[1:])
    if raw_argv and raw_argv[0] in CONTROL_SUBCOMMANDS:
        return ctl_main(raw_argv)

    parser = build_parser()
    args = parser.parse_args(raw_argv)
    early_log_buffer = LogBufferHandler()
    _configure_logging(
        level_name=args.log_level,
        verbose=args.verbose,
        log_file=args.log_file,
        log_buffer=early_log_buffer,
    )
    try:
        return _main_with_parsed_args(args, raw_argv, early_log_buffer)
    finally:
        logging.getLogger("phone_slider").removeHandler(early_log_buffer)


def _main_with_parsed_args(
    args: argparse.Namespace,
    raw_argv: list[str],
    early_log_buffer: LogBufferHandler,
) -> int:
    """Execute validated CLI command with early log buffering attached."""
    if args.doctor:
        return run_doctor(
            host=args.host or DEFAULT_HOST,
            port=args.port if args.port is not None else DEFAULT_PORT,
        )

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
            total_slides=args.slides,
            initial_slide=args.slide,
            jump_mode=args.jump_mode,
            scroll_mode=args.scroll_mode,
            deck_path=args.deck,
            admin_mode=args.admin_mode,
            admin_password=args.admin_password,
            transfer_password=args.transfer_password,
            transfer_timeout=args.transfer_timeout,
            tls=True if args.tls else None,
            tls_cert=args.tls_cert,
            tls_key=args.tls_key,
            enable_preview=False if args.no_preview else None,
            join_policy=args.join_policy,
            trust_store_path=args.trust_store,
            use_trust_store=False if args.no_trust_store else None,
        )
    except ConfigError as exc:
        logger.error("Configuration error: %s", exc)
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    if args.background and not args.daemon_child:
        return launch_background_server(raw_argv, no_qr=bool(args.no_qr))

    deck: PresentationDeck | None = None
    if config.deck_path:
        try:
            deck = load_deck(config.deck_path)
            logger.info("Loaded deck %s (%d slides)", deck.source_path.name, deck.total_slides)
        except DeckError as exc:
            logger.error("Deck error: %s", exc)
            print(f"Deck error: {exc}", file=sys.stderr)
            return 2

    window_inspector = WindowInspector()
    presentation_state = PresentationState(
        total_slides=config.total_slides,
        current_slide=config.initial_slide,
        jump_mode=config.jump_mode,
        jump_mode_auto=config.jump_mode_auto,
        deck=deck,
    )

    logger.debug(
        "Mode debug: platform=%s session=%s profile=%s hud=%s pointer=%s preview=%s admin_mode=%s tls=%s backend=%s jump_mode=%s slides=%s window_source=%s",
        sys.platform,
        os.environ.get("XDG_SESSION_TYPE", ""),
        config.profile,
        config.presentation_hud,
        config.pointer_mode,
        config.enable_preview,
        config.admin_mode,
        bool(config.tls or config.tls_cert),
        config.backend,
        presentation_state.jump_mode,
        presentation_state.total_slides,
        window_inspector.detect_source_name(),
    )

    try:
        backend = create_backend(config.backend, auto_ydotoold=config.auto_ydotoold)
        backend.start()
    except BackendError as exc:
        logger.error("Backend error: %s", exc)
        print(f"Backend error: {exc}", file=sys.stderr)
        return 1

    trust_store: TrustStore | None = None
    if config.use_trust_store:
        trust_store = (
            TrustStore(config.trust_store_path) if config.trust_store_path else TrustStore.default()
        )

    is_tty = bool(sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty())
    use_tui = (not args.plain and not args.daemon_child) and (args.tui or is_tty)

    try:
        server = create_server(
            config,
            backend,
            on_client_locked=(
                None if use_tui else (lambda tag: print(f"[SECURE] Remote locked to device: {tag}"))
            ),
            presentation=presentation_state,
            window_inspector=window_inspector,
            trust_store=trust_store,
            log_buffer=early_log_buffer,
        )
    except OSError as exc:
        backend.stop()
        if deck is not None:
            deck.close()
        logger.error("Server bind failed on %s:%s: %s", config.host, config.port, exc)
        print(f"Failed to bind server on {config.host}:{config.port}: {exc}", file=sys.stderr)
        return 1

    actual_port = server.server_address[1]
    display_ip = detect_local_ip() if config.host in ("0.0.0.0", "::", "") else config.host
    fw_iface: str | None = None

    fw_session: TemporaryFirewallPort | None = None
    hotspot_session: HotspotSession | None = None
    tls_session: TlsConfig | None = None
    hs_ssid = ""
    hs_password = ""
    pid = os.getpid()

    def _shutdown_server_async() -> None:
        threading.Thread(
            target=server.shutdown,
            name="phone-slider-shutdown",
            daemon=True,
        ).start()

    server.state.on_shutdown_requested = _shutdown_server_async

    def _handle_sigterm(signum: int, frame: object) -> None:
        logger.info("Received SIGTERM; shutting down")
        raise KeyboardInterrupt

    previous_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)
    try:
        if args.hotspot:
            logger.info("[HOTSPOT] Starting temporary Wi-Fi hotspot with internet passthrough...")
            candidate_hs = HotspotSession(
                ssid=args.hotspot_ssid,
                password=args.hotspot_password,
                ifname=args.hotspot_ifname,
            )
            hs_res = candidate_hs.start()
            if hs_res.started:
                hotspot_session = candidate_hs
                hs_ssid = hs_res.ssid
                hs_password = hs_res.password
                server.state.hotspot_info = {
                    "ssid": hs_res.ssid,
                    "ap_iface": hs_res.ap_iface,
                    "ap_ip": hs_res.ap_ip,
                    "passthrough": hs_res.passthrough,
                }
                if hs_res.ap_ip:
                    display_ip = hs_res.ap_ip
                if hs_res.ap_iface:
                    fw_iface = hs_res.ap_iface
                logger.info(
                    "[HOTSPOT] Active SSID: %r | AP IP: %s | Passthrough: %s",
                    hs_res.ssid,
                    display_ip,
                    hs_res.passthrough,
                )
                if not use_tui:
                    print(
                        f"[HOTSPOT] Active SSID: {hs_res.ssid!r} | Password: {hs_res.password!r} | AP IP: {display_ip}"
                    )
                    if not args.no_qr and hs_res.ssid:
                        wifi_qr = render_terminal_qr(
                            format_wifi_qr_payload(hs_res.ssid, hs_res.password)
                        )
                        if wifi_qr:
                            print("\n1) Scan to join Wi-Fi hotspot:")
                            print(wifi_qr)
            else:
                logger.warning("[HOTSPOT] Could not start hotspot (%s).", hs_res.reason)
                if hs_res.fallback_advice:
                    logger.warning("[HOTSPOT] Tip: %s", hs_res.fallback_advice)

        if config.tls or config.tls_cert:
            try:
                tls_session = prepare_tls_config(
                    tls_enabled=config.tls,
                    tls_cert=config.tls_cert,
                    tls_key=config.tls_key,
                    lan_ip=display_ip,
                )
                if tls_session is not None:
                    server.ssl_context = tls_session.create_ssl_context()
                    server.is_tls = True
                    server.state.tls_sha256 = tls_session.sha256_fingerprint
                    cert_kind = "ephemeral self-signed" if tls_session.is_self_signed else "custom PEM"
                    logger.info(
                        "[TLS] Enabled (%s) SHA-256=%s",
                        cert_kind,
                        tls_session.sha256_fingerprint,
                    )
            except TlsError as exc:
                logger.error("TLS error: %s", exc)
                print(f"TLS error: {exc}", file=sys.stderr)
                return 2

        scheme = "https" if server.is_tls else "http"
        url = f"{scheme}://{display_ip}:{actual_port}/{config.token}/"
        server.state.invite_url = url

        if isinstance(getattr(server.state, "ctl_secret", None), str):
            with contextlib.suppress(OSError):
                write_session_file(
                    LocalSessionInfo(
                        pid=pid,
                        host=config.host,
                        port=actual_port,
                        connect_host=resolve_loopback_connect_host(config.host),
                        is_tls=bool(server.is_tls),
                        tls_sha256=str(getattr(server.state, "tls_sha256", "") or ""),
                        token=config.token,
                        ctl_secret=server.state.ctl_secret,
                        invite_url=url,
                        profile=config.profile,
                        admin_mode=config.admin_mode,
                        started_at=float(getattr(server.state, "started_at", 0.0)),
                        hotspot=server.state.hotspot_info
                        if isinstance(getattr(server.state, "hotspot_info", None), dict)
                        else None,
                    )
                )

        if args.no_firewall_check:
            logger.info("[FIREWALL] Automatic check skipped (--no-firewall-check).")
        else:
            candidate_fw = TemporaryFirewallPort(
                config.host,
                actual_port,
                default_iface=fw_iface,
            )
            advice = candidate_fw.detect()
            if advice is None:
                logger.info("[FIREWALL] No active local firewall detected for TCP port %d.", actual_port)
            else:
                logger.info(
                    "[FIREWALL] Detected %s; requesting temporary access for TCP port %d...",
                    advice.manager,
                    actual_port,
                )
                fw_result = candidate_fw.open(advice)
                if fw_result.opened and fw_result.manager:
                    fw_session = candidate_fw
                    logger.info(
                        "[FIREWALL] Temporarily opened TCP port %d (%s); will remove on exit.",
                        actual_port,
                        fw_result.manager,
                    )
                elif not fw_result.opened:
                    logger.warning(
                        "[FIREWALL] Could not auto-open port %d (%s).",
                        actual_port,
                        fw_result.reason,
                    )
                    if fw_result.fallback_message:
                        for tip_line in fw_result.fallback_message.splitlines():
                            if tip_line.strip():
                                logger.warning("[FIREWALL] %s", tip_line.rstrip())

        logger.info(
            "Server listening on %s (profile=%s, backend=%s, ip_lock=%s, admin=%s)",
            url,
            config.profile,
            backend.name,
            "on" if config.lock_ip else "off",
            config.admin_mode,
        )

        if use_tui:
            tui_source = DirectStateSource(
                server,
                remote_url=url,
                tls_fingerprint=server.state.tls_sha256,
                no_qr=bool(args.no_qr),
                hotspot_ssid=hs_ssid,
                hotspot_password=hs_password,
                on_quit=_shutdown_server_async,
            )
            if args.tray:
                run_server_with_tray(
                    server,
                    remote_url=url,
                    main_loop=lambda stop_ev, tick_fn, _quit: run_tui_loop(
                        tui_source,
                        initial_view=args.view,
                        stop_event=stop_ev,
                        tick_fn=tick_fn,
                    ),
                )
            else:
                server_thread = threading.Thread(
                    target=server.serve_forever,
                    name="phone-slider-http",
                    daemon=True,
                )
                server_thread.start()
                try:
                    run_tui_loop(
                        tui_source,
                        initial_view=args.view,
                        stop_event=server.state._stop_event,
                    )
                finally:
                    _shutdown_server_async()
                    server_thread.join(timeout=2.0)
        else:
            print("=" * 56)
            print(f"Phone Slider v{__version__} | Profile: {config.profile} | Backend: {backend.name}")
            print("=" * 56)
            print("Open this URL on your phone:")
            print(f"  {url}")
            if display_ip == "127.0.0.1" and config.host in ("0.0.0.0", "::", ""):
                print("Note: Only loopback IP detected; connect to Wi-Fi/hotspot for phone access.")
            if config.lock_ip:
                print("Security: URL token + automatic lock to first connected IP.")
            else:
                print("Security: URL token only (--no-ip-lock enabled).")
            if config.admin_mode == "password":
                print(f"Admin Console: {url}admin (protected by preset admin password)")
            else:
                print(f"Admin Console: {url}admin (automatic: host + first connected device)")
            if tls_session is not None:
                cert_kind = "ephemeral self-signed" if tls_session.is_self_signed else "custom PEM"
                print(f"TLS ({cert_kind}): SHA-256 {tls_session.sha256_fingerprint}")

            if not args.no_qr:
                qr = render_terminal_qr(url)
                if qr:
                    step_label = "2) Scan to open remote:" if hotspot_session else "Scan QR code:"
                    print(f"\n{step_label}")
                    print(qr)

            print("\nWaiting for connection... Press Ctrl+C to stop.", flush=True)
            if args.tray:
                run_server_with_tray(server, remote_url=url)
            else:
                server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Phone Slider...")
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
        remove_session_if_pid(pid)
        server.state.close()
        server.server_close()
        backend.stop()
        if tls_session is not None:
            tls_session.cleanup()
        if fw_session is not None and not fw_session.close():
            print(
                f"[FIREWALL] Note: could not auto-remove temporary port {actual_port}; "
                "it will clear on firewall reload/reboot."
            )
        if hotspot_session is not None and not hotspot_session.stop():
            print("[HOTSPOT] Note: could not automatically tear down the temporary hotspot.")

    return 0
