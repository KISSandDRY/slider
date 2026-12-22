"""CLI entrypoint and server lifecycle orchestration for Slider."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import contextlib
import logging
import os
from pathlib import Path
import signal
import sys
import threading
from typing import Any

from . import format_version
from ._security import format_host_for_url, mask_token_in_text
from .backends import BackendError, create_backend
from .cli_args import build_parser
from .cli_completions import SUPPORTED_SHELLS, generate_completion
from .cli_doctor import create_debug_bundle, debug_bundle_main, run_doctor
from .config import DEFAULT_HOST, DEFAULT_PORT, ConfigError, RemoteConfig, build_config
from .config_lint import lint_config_file, migrate_config_file
from .ctl import CONTROL_SUBCOMMANDS, ctl_main, launch_background_server
from .errors import SliderError, report_unexpected_error
from .firewall import TemporaryFirewallPort, configure_server_firewall
from .gui_qt import detect_qt_capability, run_server_with_qt_gui
from .hotspot import HotspotSession, format_wifi_qr_payload, start_hotspot_with_logging
from .join_security import generate_join_pin
from .launch_mode import detect_launch_mode, hide_own_win32_console_window
from .log_buffer import LogBufferHandler
from .mdns import MdnsResponder, is_mdns_eligible_ip
from .network import detect_local_ip, render_terminal_qr
from .presentation import DeckError, PresentationDeck, PresentationState, load_deck
from .retention import purge_all_local_traces
from .server import SliderHTTPServer, create_server
from .session_file import (
    LocalSessionInfo,
    remove_session_if_pid,
    resolve_loopback_connect_host,
    write_session_file,
)
from .tls import TlsConfig, TlsError, format_windows_trust_instructions, prepare_tls_config
from .tray import run_server_with_tray
from .trust_store import TrustStore
from .tui import DirectStateSource, run_tui_loop
from .window_info import WindowInspector

__all__ = [
    "build_parser",
    "create_debug_bundle",
    "main",
    "run_doctor",
]

logger = logging.getLogger(__name__)


def _configure_logging(
    *,
    level_name: str | None,
    verbose: bool,
    log_file: str | None,
    log_buffer: LogBufferHandler | None = None,
    trace_events: bool = False,
) -> logging.FileHandler | None:
    resolved = "debug" if verbose else (level_name or "info")
    level = getattr(logging, resolved.upper(), logging.INFO)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    file_handler: logging.FileHandler | None = None
    if log_file:
        log_path = Path(log_file).expanduser()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform != "win32":
            fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with contextlib.suppress(OSError):
                os.fchmod(fd, 0o600)
            os.close(fd)
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        handlers.append(file_handler)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
        force=True,
    )
    trace_logger = logging.getLogger("slider.trace")
    trace_logger.setLevel(logging.INFO if trace_events else logging.WARNING)
    if log_buffer is not None:
        pkg_logger = logging.getLogger("slider")
        if log_buffer not in pkg_logger.handlers:
            pkg_logger.addHandler(log_buffer)
    return file_handler


def _configure_safe_stdio() -> None:
    """Keep console encoding intact while replacing unencodable Unicode chars on legacy consoles."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(AttributeError, ValueError, OSError):
                reconfigure(errors="replace")


def _hydrate_daemon_child_secrets(args: argparse.Namespace) -> None:
    """Read sensitive daemon flags passed via child environment variables instead of argv."""
    for env_key, attr in (
        ("SLIDER_TOKEN", "token"),
        ("SLIDER_ADMIN_PASSWORD", "admin_password"),
        ("SLIDER_TRANSFER_PASSWORD", "transfer_password"),
        ("SLIDER_HOTSPOT_PASSWORD", "hotspot_password"),
    ):
        env_val = os.environ.pop(env_key, None)
        if getattr(args, attr, None) is None and env_val is not None:
            setattr(args, attr, env_val)


def _setup_optional_hotspot(
    args: argparse.Namespace,
    server: SliderHTTPServer,
    *,
    use_tui: bool,
    display_ip: str,
) -> tuple[HotspotSession | None, str, str, str, str | None]:
    """Start temporary hotspot if requested; return ``(session, ssid, password, display_ip, fw_iface)``."""
    if not args.hotspot:
        return None, "", "", display_ip, None
    candidate = HotspotSession(
        ssid=args.hotspot_ssid,
        password=args.hotspot_password,
        ifname=args.hotspot_ifname,
    )
    hs_res = start_hotspot_with_logging(candidate)
    if not hs_res.started:
        return None, "", "", display_ip, None
    server.state.hotspot_info = {
        "ssid": hs_res.ssid,
        "ap_iface": hs_res.ap_iface,
        "ap_ip": hs_res.ap_ip,
        "passthrough": hs_res.passthrough,
    }
    next_ip = hs_res.ap_ip or display_ip
    fw_iface = hs_res.ap_iface or None
    if not use_tui and not getattr(args, "daemon_child", False):
        print(f"Hotspot active SSID: {hs_res.ssid!r} | Password: {hs_res.password!r} | AP IP: {next_ip}")
        if not args.no_qr and hs_res.ssid:
            wifi_qr = render_terminal_qr(format_wifi_qr_payload(hs_res.ssid, hs_res.password))
            if wifi_qr:
                print("\n1) Scan to join Wi-Fi hotspot:")
                print(wifi_qr)
    return candidate, hs_res.ssid, hs_res.password, next_ip, fw_iface


def _run_foreground_interface(
    *,
    args: argparse.Namespace,
    config: RemoteConfig,
    server: SliderHTTPServer,
    backend_name: str,
    url: str,
    display_ip: str,
    tls_session: TlsConfig | None,
    hotspot_active: bool,
    hs_ssid: str,
    hs_password: str,
    launch_mode: str,
    shutdown_async: Any,
) -> None:
    """Run PySide6 Qt GUI, TUI, desktop tray, or classic plain console serving loop."""
    use_tui = launch_mode == "tui"
    if launch_mode == "gui":
        if not getattr(args, "gui", False):
            hide_own_win32_console_window()
        if run_server_with_qt_gui(server, remote_url=url):
            return
        print(
            "[GUI] PySide6 unavailable; falling back to terminal/tray mode (`pip install 'slider[gui]'`).",
            file=sys.stderr,
        )
    if use_tui:
        tui_source = DirectStateSource(
            server,
            remote_url=url,
            tls_fingerprint=server.state.tls_sha256,
            no_qr=bool(args.no_qr),
            hotspot_ssid=hs_ssid,
            hotspot_password=hs_password,
            on_quit=shutdown_async,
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
            return
        server_thread = threading.Thread(target=server.serve_forever, name="slider-http", daemon=True)
        server_thread.start()
        try:
            run_tui_loop(tui_source, initial_view=args.view, stop_event=server.state.stop_event)
        finally:
            shutdown_async()
            server_thread.join(timeout=2.0)
        return

    if not getattr(args, "daemon_child", False):
        _print_plain_banner(
            config=config,
            backend_name=backend_name,
            url=url,
            mdns_url=server.state.mdns_url,
            display_ip=display_ip,
            tls_session=tls_session,
            hotspot_active=hotspot_active,
            no_qr=bool(args.no_qr),
        )
    if args.tray:
        run_server_with_tray(server, remote_url=url)
    else:
        server.serve_forever()


def _config_subcommand_main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="slider config",
        description="Lint or safely migrate Slider .toml/.json configuration files.",
    )
    sub = parser.add_subparsers(dest="action", required=True)
    p_lint = sub.add_parser("lint", help="Validate a config file with line-level diagnostics.")
    p_lint.add_argument("path", help="Path to .toml or .json config file.")
    p_mig = sub.add_parser(
        "migrate", help="Upgrade deprecated keys and schema_version with automatic .bak backup."
    )
    p_mig.add_argument("path", help="Path to .toml or .json config file.")
    p_mig.add_argument("--dry-run", action="store_true", help="Print unified diff without writing.")
    args = parser.parse_args(list(argv))
    target = Path(args.path).expanduser()
    if args.action == "lint":
        report = lint_config_file(target)
        for diag in report.diagnostics:
            print(diag.format_line())
        if report.ok:
            print(f"OK: {target} passed config lint (schema v{report.schema_version}).")
            return 0
        return 2
    try:
        res = migrate_config_file(target, dry_run=bool(args.dry_run))
    except (FileNotFoundError, ValueError) as exc:
        print(f"Config migration error: {exc}", file=sys.stderr)
        return 2
    if not res["changed"]:
        print(f"No migration needed for {target}.")
        return 0
    if res["diff"]:
        print(res["diff"], end="")
    if res["dry_run"]:
        print("Dry run only — no files modified.")
    else:
        print(f"Migrated {target} (backup saved to {res['backup_path']}).")
    return 0


def _completions_subcommand_main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="slider completions",
        description="Print shell completion script for bash, zsh, fish, or PowerShell.",
    )
    parser.add_argument("shell", choices=SUPPORTED_SHELLS, help="Target shell.")
    args = parser.parse_args(list(argv))
    print(generate_completion(args.shell), end="")
    return 0


def _purge_traces_subcommand_main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="slider purge-traces",
        description="Remove all local Slider caches, session files, logs, trust store, and GUI preferences.",
    )
    parser.parse_args(list(argv))
    res = purge_all_local_traces()
    if res["removed"]:
        print(f"Purged {res['removed_count']} local Slider trace path(s):")
        for item in res["removed"]:
            print(f"  - {item}")
    else:
        print("No local Slider trace files found on this machine.")
    if res["errors"]:
        for err in res["errors"]:
            print(f"Warning: could not remove {err}", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    _configure_safe_stdio()
    raw_argv = list(argv) if argv is not None else list(sys.argv[1:])
    verbose_requested = any(tok in ("-v", "--verbose") or tok == "debug" for tok in raw_argv)
    try:
        if raw_argv and raw_argv[0] == "debug-bundle":
            return debug_bundle_main(raw_argv[1:])
        if raw_argv and raw_argv[0] == "config":
            return _config_subcommand_main(raw_argv[1:])
        if raw_argv and raw_argv[0] == "completions":
            return _completions_subcommand_main(raw_argv[1:])
        if raw_argv and raw_argv[0] == "purge-traces":
            return _purge_traces_subcommand_main(raw_argv[1:])
        if raw_argv and raw_argv[0] in CONTROL_SUBCOMMANDS:
            return ctl_main(raw_argv)

        parser = build_parser()
        args = parser.parse_args(raw_argv)
        is_ephemeral_flag = bool(getattr(args, "ephemeral", False))
        effective_log_file = None if is_ephemeral_flag else args.log_file
        early_log_buffer = LogBufferHandler(enable_spool=not is_ephemeral_flag)
        file_handler = _configure_logging(
            level_name=args.log_level,
            verbose=args.verbose,
            log_file=effective_log_file,
            log_buffer=early_log_buffer,
            trace_events=bool(args.trace_events),
        )
        try:
            return _main_with_parsed_args(args, raw_argv, early_log_buffer)
        finally:
            logging.getLogger("slider").removeHandler(early_log_buffer)
            early_log_buffer.close()
            if file_handler is not None:
                logging.getLogger().removeHandler(file_handler)
                file_handler.close()
    except SliderError as exc:
        report_unexpected_error(exc, verbose=verbose_requested)
        return 2
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
    except Exception as exc:
        report_unexpected_error(exc, verbose=verbose_requested)
        return 1


def _build_runtime_config(args: argparse.Namespace) -> RemoteConfig:
    resolved_pin = args.join_pin
    if not resolved_pin and getattr(args, "require_pin", False):
        resolved_pin = generate_join_pin()
    return build_config(
        config_path=args.config,
        host=args.host,
        port=args.port,
        random_port=True if args.random_port else None,
        token=args.token,
        lock_ip=False if args.no_ip_lock else None,
        title=args.title,
        mode=args.mode,
        backend=args.backend,
        auto_ydotoold=False if args.no_ydotoold else None,
        total_slides=args.slides,
        initial_slide=args.slide,
        jump_mode=args.jump_mode,
        scroll_mode=args.scroll_mode,
        deck_path=args.deck,
        admin_mode=args.admin_mode,
        admin_password=args.admin_password,
        join_pin=resolved_pin,
        transfer_password=args.transfer_password,
        transfer_timeout=args.transfer_timeout,
        tls=True if args.tls else None,
        tls_cert=args.tls_cert,
        tls_key=args.tls_key,
        enable_preview=False if args.no_preview else None,
        enable_overlay=False if args.no_overlay else None,
        rehearsal_mode=True if args.rehearsal else None,
        target_minutes=args.target_minutes,
        qa_enabled=True if args.qa else None,
        enable_mdns=False if args.no_mdns else None,
        mdns_name=args.mdns_name,
        join_policy=args.join_policy,
        trust_store_path=args.trust_store,
        use_trust_store=False if args.no_trust_store else None,
        retention_minutes=args.retention_minutes,
        purge_on_exit=True if args.purge_on_exit else None,
        ephemeral=True if args.ephemeral else None,
    )


def _setup_optional_mdns(
    config: RemoteConfig, server: SliderHTTPServer, display_ip: str, actual_port: int, scheme: str
) -> MdnsResponder | None:
    if not (config.enable_mdns and is_mdns_eligible_ip(display_ip)):
        return None
    candidate = MdnsResponder(
        name=config.mdns_name,
        ipv4=display_ip,
        port=actual_port,
        is_tls=server.is_tls,
    )
    if candidate.start():
        server.state.mdns_url = f"{scheme}://{candidate.hostname}:{actual_port}/{config.token}/"
        server.state.set_mdns_responder(candidate, scheme=scheme, port=actual_port)
        return candidate
    return None


def _configure_optional_tls(
    config: RemoteConfig, server: SliderHTTPServer, display_ip: str
) -> TlsConfig | None:
    if not (config.tls or config.tls_cert):
        return None
    extra_dns: tuple[str, ...] = (
        (f"{config.mdns_name}.local",) if (config.enable_mdns and config.mdns_name) else ()
    )
    tls_session = prepare_tls_config(
        tls_enabled=config.tls,
        tls_cert=config.tls_cert,
        tls_key=config.tls_key,
        lan_ip=display_ip,
        extra_dns_names=extra_dns,
    )
    if tls_session is not None:
        server.ssl_context = tls_session.create_ssl_context()
        server.is_tls = True
        server.state.tls_sha256 = tls_session.sha256_fingerprint
    return tls_session


def _register_win32_console_ctrl_handler(on_close: Callable[[], None]) -> Any:
    """Register a Win32 ``SetConsoleCtrlHandler`` callback for console close/logoff/shutdown."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
        kernel32.SetConsoleCtrlHandler.argtypes = (handler_type, wintypes.BOOL)
        kernel32.SetConsoleCtrlHandler.restype = wintypes.BOOL

        def _ctrl_handler(ctrl_type: int) -> int:
            # 1=CTRL_BREAK_EVENT, 2=CTRL_CLOSE_EVENT, 5=CTRL_LOGOFF_EVENT, 6=CTRL_SHUTDOWN_EVENT
            if ctrl_type in (1, 2, 5, 6):
                with contextlib.suppress(Exception):
                    on_close()
                return 1
            return 0

        callback = handler_type(_ctrl_handler)
        if kernel32.SetConsoleCtrlHandler(callback, True):
            return (kernel32, callback)
    except Exception:
        logger.debug("Could not register Win32 console control handler", exc_info=True)
    return None


def _unregister_win32_console_ctrl_handler(handle: Any) -> None:
    if not handle or sys.platform != "win32":
        return
    with contextlib.suppress(Exception):
        kernel32, callback = handle
        kernel32.SetConsoleCtrlHandler(callback, False)


def _install_stop_signals(on_close: Callable[[], None]) -> tuple[Any, Any, Any]:
    """Install SIGTERM/SIGHUP and Win32 console-close handlers; return handles to restore."""

    def _handle_stop_signal(signum: int, frame: object) -> None:
        sig_name = (
            signal.Signals(signum).name if signum in signal.Signals._value2member_map_ else str(signum)
        )
        logger.info("Received %s; shutting down", sig_name)
        raise KeyboardInterrupt

    try:
        previous_sigterm: Any = signal.signal(signal.SIGTERM, _handle_stop_signal)
    except ValueError:
        previous_sigterm = None
    previous_sighup: Any = None
    if hasattr(signal, "SIGHUP"):
        with contextlib.suppress(ValueError, OSError):
            previous_sighup = signal.signal(signal.SIGHUP, _handle_stop_signal)
    win32_handle = _register_win32_console_ctrl_handler(on_close)
    return previous_sigterm, previous_sighup, win32_handle


def _restore_stop_signals(previous_sigterm: Any, previous_sighup: Any, win32_handle: Any) -> None:
    _unregister_win32_console_ctrl_handler(win32_handle)
    if previous_sighup is not None and hasattr(signal, "SIGHUP"):
        with contextlib.suppress(ValueError, OSError):
            signal.signal(signal.SIGHUP, previous_sighup)
    if previous_sigterm is not None:
        with contextlib.suppress(ValueError):
            signal.signal(signal.SIGTERM, previous_sigterm)


def _build_presentation_components(
    config: RemoteConfig,
) -> tuple[PresentationDeck | None, WindowInspector, PresentationState]:
    deck: PresentationDeck | None = None
    if config.deck_path:
        deck = load_deck(config.deck_path, use_disk_cache=not config.ephemeral)
        logger.info("Loaded deck %s (%d slides)", deck.source_path.name, deck.total_slides)
    window_inspector = WindowInspector()
    presentation_state = PresentationState(
        total_slides=config.total_slides,
        current_slide=config.initial_slide,
        jump_mode=config.jump_mode,
        jump_mode_auto=config.jump_mode_auto,
        deck=deck,
        use_disk_cache=not config.ephemeral,
    )
    return deck, window_inspector, presentation_state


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
            as_json=bool(args.as_json),
        )

    if args.daemon_child:
        _hydrate_daemon_child_secrets(args)

    try:
        config = _build_runtime_config(args)
    except ConfigError as exc:
        logger.error("Configuration error: %s", exc)
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    early_log_buffer.set_redacted_token(config.token)
    if args.background and not args.daemon_child:
        return launch_background_server(raw_argv, no_qr=bool(args.no_qr))

    try:
        deck, window_inspector, presentation_state = _build_presentation_components(config)
    except DeckError as exc:
        logger.error("Deck error: %s", exc)
        print(f"Deck error: {exc}", file=sys.stderr)
        return 2
    logger.debug(
        "Mode debug: platform=%s session=%s mode=%s hud=%s pointer=%s preview=%s admin_mode=%s tls=%s backend=%s jump_mode=%s slides=%s window_source=%s",
        sys.platform,
        os.environ.get("XDG_SESSION_TYPE", ""),
        config.mode,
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
        if deck is not None:
            deck.close()
        logger.error("Backend error: %s", exc)
        print(f"Backend error: {exc}", file=sys.stderr)
        return 1

    trust_store = (
        (TrustStore(config.trust_store_path) if config.trust_store_path else TrustStore.default())
        if (config.use_trust_store and not config.ephemeral)
        else None
    )

    qt_cap = detect_qt_capability()
    launch_mode = detect_launch_mode(
        args,
        has_display=qt_cap.has_display,
        has_pyside6=qt_cap.has_pyside6,
    )
    use_tui = launch_mode == "tui"

    try:
        server = create_server(
            config,
            backend,
            on_client_locked=(
                None if use_tui else (lambda tag: print(f"Remote locked to device: {tag}"))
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
        port_desc = "random port" if config.random_port else config.port
        logger.error("Server bind failed on %s:%s: %s", config.host, port_desc, exc)
        print(f"Failed to bind server on {config.host}:{port_desc}: {exc}", file=sys.stderr)
        return 1

    actual_port = server.server_address[1]
    display_ip = detect_local_ip() if config.host in ("0.0.0.0", "::", "") else config.host
    fw_session: TemporaryFirewallPort | None = None
    hotspot_session: HotspotSession | None = None
    tls_session: TlsConfig | None = None
    mdns_session: MdnsResponder | None = None
    pid = os.getpid()

    def _shutdown_server_async() -> None:
        server.state.close()
        close_active = getattr(server, "close_active_connections", None)
        if callable(close_active):
            close_active()
        threading.Thread(target=server.shutdown, name="slider-shutdown", daemon=True).start()

    server.state.on_shutdown_requested = _shutdown_server_async

    cleanup_lock = threading.Lock()
    cleaned_up = False
    previous_sigterm: Any = None
    previous_sighup: Any = None
    win32_ctrl_handle: Any = None

    def _cleanup_once() -> None:
        nonlocal cleaned_up
        with cleanup_lock:
            if cleaned_up:
                return
            cleaned_up = True
        _restore_stop_signals(previous_sigterm, previous_sighup, win32_ctrl_handle)
        _cleanup_server_resources(
            previous_sigterm=None,
            pid=pid,
            server=server,
            backend=backend,
            tls_session=tls_session,
            fw_session=fw_session,
            hotspot_session=hotspot_session,
            mdns_session=mdns_session,
            actual_port=actual_port,
        )

    previous_sigterm, previous_sighup, win32_ctrl_handle = _install_stop_signals(_cleanup_once)
    try:
        hotspot_session, hs_ssid, hs_password, display_ip, fw_iface = _setup_optional_hotspot(
            args, server, use_tui=use_tui, display_ip=display_ip
        )

        try:
            tls_session = _configure_optional_tls(config, server, display_ip)
        except TlsError as exc:
            logger.error("TLS error: %s", exc)
            print(f"TLS error: {exc}", file=sys.stderr)
            return 2

        scheme = "https" if server.is_tls else "http"
        url = f"{scheme}://{format_host_for_url(display_ip)}:{actual_port}/{config.token}/"
        server.state.invite_url = url
        mdns_session = _setup_optional_mdns(config, server, display_ip, actual_port, scheme)
        if not config.ephemeral:
            _persist_runtime_session(
                server=server,
                config=config,
                pid=pid,
                actual_port=actual_port,
                invite_url=url,
            )

        candidate_fw = (
            None
            if args.no_firewall_check
            else TemporaryFirewallPort(config.host, actual_port, default_iface=fw_iface)
        )
        if configure_server_firewall(candidate_fw, actual_port, skip=bool(args.no_firewall_check)):
            fw_session = candidate_fw

        logger.info(
            "Server listening on %s (mode=%s, backend=%s, ip_lock=%s, admin=%s)",
            mask_token_in_text(url, config.token),
            config.mode,
            backend.name,
            "on" if config.lock_ip else "off",
            config.admin_mode,
        )
        _run_foreground_interface(
            args=args,
            config=config,
            server=server,
            backend_name=backend.name,
            url=url,
            display_ip=display_ip,
            tls_session=tls_session,
            hotspot_active=hotspot_session is not None,
            hs_ssid=hs_ssid,
            hs_password=hs_password,
            launch_mode=launch_mode,
            shutdown_async=_shutdown_server_async,
        )
    except KeyboardInterrupt:
        print("\nShutting down Slider...")
    finally:
        _cleanup_once()
    return 0


def _cleanup_server_resources(
    *,
    previous_sigterm: Any,
    pid: int,
    server: Any,
    backend: Any,
    tls_session: TlsConfig | None,
    fw_session: TemporaryFirewallPort | None,
    hotspot_session: HotspotSession | None,
    mdns_session: MdnsResponder | None = None,
    actual_port: int,
) -> None:
    if previous_sigterm is not None:
        with contextlib.suppress(ValueError):
            signal.signal(signal.SIGTERM, previous_sigterm)
    remove_session_if_pid(pid)
    server.state.close()
    close_active = getattr(server, "close_active_connections", None)
    if callable(close_active):
        close_active()
    server.server_close()
    backend.stop()
    if mdns_session is not None:
        mdns_session.stop()
    if tls_session is not None:
        tls_session.cleanup()
    if fw_session is not None and not fw_session.close():
        print(
            f"Note: could not auto-remove temporary firewall port {actual_port}; "
            "it will clear on firewall reload/reboot."
        )
    if hotspot_session is not None and not hotspot_session.stop():
        print("Note: could not automatically tear down the temporary hotspot.")


def _persist_runtime_session(
    *,
    server: object,
    config: object,
    pid: int,
    actual_port: int,
    invite_url: str,
) -> None:
    """Persist runtime local session metadata when real server state is active."""
    state = getattr(server, "state", None)
    ctl_secret = getattr(state, "ctl_secret", None)
    if not isinstance(ctl_secret, str):
        return
    hs_info = getattr(state, "hotspot_info", None)
    with contextlib.suppress(OSError):
        write_session_file(
            LocalSessionInfo(
                pid=pid,
                host=getattr(config, "host", "0.0.0.0"),
                port=actual_port,
                connect_host=resolve_loopback_connect_host(getattr(config, "host", "0.0.0.0")),
                is_tls=bool(getattr(server, "is_tls", False)),
                tls_sha256=str(getattr(state, "tls_sha256", "") or ""),
                token=getattr(config, "token", ""),
                ctl_secret=ctl_secret,
                invite_url=invite_url,
                mode=getattr(config, "mode", "presentation"),
                admin_mode=getattr(config, "admin_mode", "first"),
                started_at=float(getattr(state, "started_at", 0.0)),
                hotspot=hs_info if isinstance(hs_info, dict) else None,
            )
        )


def _print_plain_banner(
    *,
    config: object,
    backend_name: str,
    url: str,
    mdns_url: str = "",
    display_ip: str,
    tls_session: TlsConfig | None,
    hotspot_active: bool,
    no_qr: bool,
) -> None:
    """Print startup banner, security summary, and QR code for plain console runs."""
    print("=" * 56)
    print(f"Slider v{format_version()} | Mode: {config.mode} | Backend: {backend_name}")  # type: ignore[attr-defined]
    print("=" * 56)
    print("Open this URL on your phone:")
    print(f"  {url}")
    if mdns_url:
        print(f"  mDNS: {mdns_url}")
    if display_ip == "127.0.0.1" and getattr(config, "host", "") in ("0.0.0.0", "::", ""):
        print("Note: Only loopback IP detected; connect to Wi-Fi/hotspot for phone access.")
    if getattr(config, "lock_ip", True):
        print("Security: URL token + automatic lock to first connected IP.")
    else:
        print("Security: URL token only (--no-ip-lock enabled).")
    if getattr(config, "admin_mode", "first") == "password":
        print(f"Admin Console: {url}admin (protected by preset admin password)")
    else:
        print(f"Admin Console: {url}admin (automatic: host + first connected device)")
    if tls_session is not None:
        cert_kind = (
            f"ephemeral self-signed via {tls_session.tls_backend}"
            if tls_session.is_self_signed
            else "custom PEM"
        )
        print(f"TLS ({cert_kind}): SHA-256 {tls_session.sha256_fingerprint}")
        if tls_session.is_self_signed and sys.platform == "win32":
            print(format_windows_trust_instructions(tls_session.cert_path))

    if not no_qr:
        qr = render_terminal_qr(url)
        if qr:
            step_label = "2) Scan to open remote:" if hotspot_active else "Scan QR code:"
            print(f"\n{step_label}")
            print(qr)

    print("\nWaiting for connection... Press Ctrl+C to stop.", flush=True)
