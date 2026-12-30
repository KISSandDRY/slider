"""CLI entrypoint and server lifecycle orchestration for Slider."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import contextlib
import json
import logging
import os
from pathlib import Path
import signal
import sys
import threading
import time
from typing import Any

from . import format_version
from ._security import format_host_for_url, mask_token_in_text
from .backends import BackendError, create_backend
from .cli_args import build_parser
from .cli_completions import SUPPORTED_SHELLS, generate_completion, install_completion
from .cli_doctor import run_doctor
from .config import DEFAULT_HOST, DEFAULT_PORT, ConfigError, RemoteConfig, build_config
from .config_lint import lint_config_file, migrate_config_file
from .ctl import (
    CONTROL_SUBCOMMANDS,
    ControlError,
    ctl_main,
    launch_background_server,
    read_active_session,
)
from .errors import SliderError, report_unexpected_error
from .firewall import TemporaryFirewallPort, configure_server_firewall
from .gui_qt import detect_qt_capability, run_attached_qt_gui, run_server_with_qt_gui
from .instance_lock import SingleInstanceLock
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
from .trust_store import TrustStore
from .tui import DirectStateSource, run_tui_loop
from .window_info import WindowInspector

__all__ = [
    "build_parser",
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
    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(level)
    handlers: list[logging.Handler] = [stream_handler]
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
        file_handler.setLevel(level)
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
        # Always capture DEBUG inside LogBufferHandler so Web Admin / TUI / GUI "All levels"
        # displays DEBUG records without flooding stdout (which stays at *level*).
        log_buffer.setLevel(logging.DEBUG)
        pkg_logger = logging.getLogger("slider")
        pkg_logger.setLevel(logging.DEBUG)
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
        ("SLIDER_WEBHOOK_SECRET", "webhook_secret"),
    ):
        env_val = os.environ.pop(env_key, None)
        if getattr(args, attr, None) is None and env_val is not None:
            setattr(args, attr, env_val)


def _run_foreground_interface(
    *,
    args: argparse.Namespace,
    config: RemoteConfig,
    server: SliderHTTPServer,
    backend_name: str,
    url: str,
    display_ip: str,
    tls_session: TlsConfig | None,
    launch_mode: str,
    shutdown_async: Any,
    hot_reload_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    standby_fns: tuple[Callable[[], dict[str, Any]], Callable[[], dict[str, Any]], Callable[[], bool]]
    | None = None,
    start_in_standby: bool = False,
) -> None:
    """Run PySide6 Qt GUI, TUI, or non-interactive console serving loop."""
    use_tui = launch_mode == "tui"
    if launch_mode == "gui":
        if not getattr(args, "gui", False):
            hide_own_win32_console_window()
        prev_shutdown_cb = server.state.on_shutdown_requested
        prev_standby_flag = server.state.shutdown_enters_standby
        if standby_fns is not None:
            stop_standby_cb = standby_fns[0]

            def _gui_external_stop() -> None:
                def _worker() -> None:
                    with contextlib.suppress(Exception):
                        stop_standby_cb()
                    with contextlib.suppress(Exception):
                        server.state.event_bus.publish("state", {"standby": True, "external_stop": True})

                threading.Thread(target=_worker, name="slider-gui-external-stop", daemon=True).start()

            server.state.on_shutdown_requested = _gui_external_stop
            server.state.shutdown_enters_standby = True
        try:
            if run_server_with_qt_gui(
                server,
                remote_url=url,
                start_in_standby=start_in_standby,
                hot_reload_fn=hot_reload_fn,
                standby_fns=standby_fns,
            ):
                return
        finally:
            server.state.on_shutdown_requested = prev_shutdown_cb
            server.state.shutdown_enters_standby = prev_standby_flag
        print(
            "[GUI] PySide6 unavailable; falling back to terminal mode (`pip install 'slider[gui]'`).",
            file=sys.stderr,
        )
    if use_tui:
        tui_source = DirectStateSource(
            server,
            remote_url=url,
            tls_fingerprint=server.state.tls_sha256,
            no_qr=bool(args.no_qr),
            on_quit=shutdown_async,
        )
        server_thread = threading.Thread(target=server.serve_forever, name="slider-http", daemon=True)
        server_thread.start()
        try:
            run_tui_loop(tui_source, stop_event=server.state.stop_event)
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
            no_qr=bool(args.no_qr),
        )
    server.serve_forever()


def _format_effective_config_dict(cfg: RemoteConfig) -> dict[str, Any]:
    """Build a secret-redacted dictionary of effective Slider configuration values."""
    return {
        "host": cfg.host,
        "port": cfg.port,
        "random_port": cfg.random_port,
        "mode": cfg.mode,
        "title": cfg.title,
        "backend": cfg.backend,
        "auto_start_daemon": cfg.auto_start_daemon,
        "lock_ip": cfg.lock_ip,
        "admin_mode": cfg.admin_mode,
        "admin_password": "<set>" if cfg.admin_password else None,
        "join_pin": "<set>" if cfg.join_pin else None,
        "join_policy": cfg.join_policy,
        "transfer_password": "<set>" if cfg.transfer_password else None,
        "transfer_timeout": cfg.transfer_timeout,
        "tls": cfg.tls,
        "tls_cert": cfg.tls_cert,
        "tls_key": "<set>" if cfg.tls_key else None,
        "enable_preview": cfg.enable_preview,
        "enable_overlay": cfg.enable_overlay,
        "rehearsal_mode": cfg.rehearsal_mode,
        "target_minutes": cfg.target_minutes,
        "qa_enabled": cfg.qa_enabled,
        "qa_moderation": cfg.qa_moderation,
        "client_paint_enabled": cfg.client_paint_enabled,
        "auto_viewer_on_connect": cfg.auto_viewer_on_connect,
        "max_clients": cfg.max_clients,
        "clipboard_enabled": cfg.clipboard_enabled,
        "target_monitor": cfg.target_monitor,
        "enable_mdns": cfg.enable_mdns,
        "mdns_name": cfg.mdns_name,
        "use_trust_store": cfg.use_trust_store,
        "trust_store_path": cfg.trust_store_path,
        "purge_on_exit": cfg.purge_on_exit,
        "zero_trace": cfg.ephemeral,
        "jump_mode": cfg.jump_mode,
        "deck_path": cfg.deck_path,
        "trusted_proxies": list(cfg.trusted_proxies),
        "webhooks": list(cfg.webhooks),
        "webhook_secret": "<set>" if cfg.webhook_secret else None,
    }


def _format_toml_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int | float):
        return str(val)
    if isinstance(val, list):
        return "[" + ", ".join(_format_toml_value(item) for item in val) + "]"
    return json.dumps(str(val))


def _config_subcommand_main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="slider config",
        description="Inspect, lint, or safely migrate Slider .toml/.json configuration files.",
    )
    sub = parser.add_subparsers(dest="action", required=True)
    for alias in ("show", "list"):
        p_show = sub.add_parser(
            alias, help="Show the resolved effective Slider configuration (with secrets redacted)."
        )
        p_show.add_argument("-c", "--config", default=None, help="Optional .toml or .json config file.")
        p_show.add_argument(
            "--json", dest="as_json", action="store_true", help="Output configuration as JSON."
        )
    p_lint = sub.add_parser("lint", help="Validate a config file with line-level diagnostics.")
    p_lint.add_argument("path", help="Path to .toml or .json config file.")
    p_mig = sub.add_parser(
        "migrate", help="Upgrade deprecated keys and schema_version with automatic .bak backup."
    )
    p_mig.add_argument("path", help="Path to .toml or .json config file.")
    p_mig.add_argument("--dry-run", action="store_true", help="Print unified diff without writing.")
    args = parser.parse_args(list(argv))
    if args.action in ("show", "list"):
        cfg_path = Path(args.config).expanduser() if args.config else None
        try:
            cfg = build_config(config_path=cfg_path)
        except ConfigError as exc:
            print(f"Configuration error: {exc}", file=sys.stderr)
            return 2
        effective = _format_effective_config_dict(cfg)
        if args.as_json:
            print(json.dumps(effective, indent=2))
            return 0
        print(f"# Slider {format_version()} effective configuration")
        if cfg_path is not None:
            print(f"# Source file: {cfg_path}")
        for key, val in effective.items():
            if val is None:
                print(f"# {key} = <unset>")
            else:
                print(f"{key} = {_format_toml_value(val)}")
        return 0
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
        description="Print or install shell completion scripts for bash, zsh, fish, or PowerShell.",
    )
    parser.add_argument(
        "target",
        choices=(*SUPPORTED_SHELLS, "install"),
        help="Target shell to print, or 'install' to install completions for your shell.",
    )
    parser.add_argument(
        "install_shell",
        nargs="?",
        choices=SUPPORTED_SHELLS,
        default=None,
        help="Optional shell name when using 'slider completions install [shell]'.",
    )
    args = parser.parse_args(list(argv))
    if args.target == "install":
        shell_name, dest, reload_hint = install_completion(args.install_shell)
        print(f"Installed {shell_name} completions to: {dest}")
        print(f"Activate now with: {reload_hint}")
        return 0
    if args.install_shell is not None:
        parser.error(
            f"Unexpected extra argument {args.install_shell!r} for 'slider completions {args.target}'."
        )
    print(generate_completion(args.target), end="")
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


def _validate_parsed_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Reject contradictory or standalone-nonsensical CLI flag combinations before startup."""
    if getattr(args, "as_json", False) and not getattr(args, "doctor", False):
        parser.error(
            "--json can only be used with --doctor "
            "(or use 'slider status --json', 'slider clients --json', or 'slider config show --json')."
        )
    if getattr(args, "tls", False) and getattr(args, "no_tls", False):
        parser.error("Cannot combine --tls and --no-tls.")
    if getattr(args, "gui", False) and getattr(args, "no_gui", False):
        parser.error("Cannot combine --gui and --no-gui.")
    if getattr(args, "gui", False) and getattr(args, "tui", False):
        parser.error("Cannot combine --gui and --tui.")
    if getattr(args, "mdns", False) and getattr(args, "no_mdns", False):
        parser.error("Cannot combine --mdns and --no-mdns.")
    if getattr(args, "join_pin", None) and getattr(args, "require_pin", False):
        parser.error("Cannot combine --join-pin with --require-pin.")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    _configure_safe_stdio()
    raw_argv = list(argv) if argv is not None else list(sys.argv[1:])
    verbose_requested = any(tok in ("-v", "--verbose") or tok == "debug" for tok in raw_argv)
    try:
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
        _validate_parsed_args(parser, args)
        is_zero_trace = bool(getattr(args, "zero_trace", False))
        effective_log_file = None if is_zero_trace else args.log_file
        early_log_buffer = LogBufferHandler(enable_spool=not is_zero_trace)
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
    tls_override: bool | None = None
    if getattr(args, "no_tls", False):
        tls_override = False
    elif getattr(args, "tls", False):
        tls_override = True
    return build_config(
        config_path=args.config,
        host=args.host,
        port=args.port,
        random_port=True if args.random_port else None,
        token=args.token,
        lock_ip=False if args.no_ip_lock else None,
        title=args.title,
        auto_title_mode=getattr(args, "auto_title_mode", None),
        mode=args.mode,
        backend=args.backend,
        auto_start_daemon=False if getattr(args, "no_auto_daemon", False) else None,
        initial_slide=args.slide,
        jump_mode=args.jump_mode,
        deck_path=args.deck,
        admin_mode=args.admin_mode,
        admin_password=args.admin_password,
        join_pin=resolved_pin,
        transfer_password=args.transfer_password,
        transfer_timeout=args.transfer_timeout,
        tls=tls_override,
        tls_cert=args.tls_cert,
        tls_key=args.tls_key,
        enable_preview=False if args.no_preview else None,
        enable_overlay=False if args.no_overlay else None,
        rehearsal_mode=True if args.rehearsal else None,
        target_minutes=args.target_minutes,
        qa_enabled=True if args.qa else None,
        enable_mdns=(False if args.no_mdns else (True if getattr(args, "mdns", None) else None)),
        mdns_name=args.mdns_name,
        join_policy=args.join_policy,
        trust_store_path=args.trust_store,
        use_trust_store=False if args.no_trust_store else None,
        purge_on_exit=True if args.purge_on_exit else None,
        zero_trace=True if getattr(args, "zero_trace", False) else None,
        trusted_proxies=args.trust_proxy,
        target_monitor=args.monitor,
        webhooks=args.webhook,
        webhook_secret=args.webhook_secret,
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
    config: RemoteConfig,
    server: SliderHTTPServer,
    display_ip: str,
    *,
    strict: bool = False,
) -> TlsConfig | None:
    if not (config.tls or config.tls_cert):
        server.ssl_context = None
        server.is_tls = False
        server.state.tls_sha256 = ""
        server.state.tls_cert_info = {}
        server.state.tls_ca_cert_path = None
        return None
    extra_dns: tuple[str, ...] = (
        (f"{config.mdns_name}.local",) if (config.enable_mdns and config.mdns_name) else ()
    )
    try:
        tls_session = prepare_tls_config(
            tls_enabled=config.tls,
            tls_cert=config.tls_cert,
            tls_key=config.tls_key,
            lan_ip=display_ip,
            extra_dns_names=extra_dns,
            ephemeral=bool(config.ephemeral),
        )
    except TlsError as exc:
        if not strict and not config.tls_cert:
            logger.warning(
                "Default TLS unavailable (%s); falling back to HTTP. Install 'slider[tls]' or 'openssl' for HTTPS.",
                exc,
            )
            server.ssl_context = None
            server.is_tls = False
            server.state.tls_sha256 = ""
            server.state.tls_cert_info = {}
            server.state.tls_ca_cert_path = None
            return None
        raise
    if tls_session is not None:
        server.ssl_context = tls_session.create_ssl_context()
        server.is_tls = True
        server.state.tls_sha256 = tls_session.sha256_fingerprint
        server.state.tls_cert_info = dict(tls_session.cert_info)
        server.state.tls_ca_cert_path = tls_session.ca_cert_path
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


def _requests_isolated_server_instance(args: argparse.Namespace) -> bool:
    """Return True when the user explicitly asked for a separate bind/config/zero-trace server."""
    return any(
        (
            getattr(args, "port", None) is not None,
            bool(getattr(args, "random_port", False)),
            bool(getattr(args, "zero_trace", False)),
            bool(getattr(args, "config", None)),
            bool(getattr(args, "host", None)),
            bool(getattr(args, "tls", False)),
            bool(getattr(args, "tls_cert", None)),
            bool(getattr(args, "token", None)),
        )
    )


def _detect_external_running_session() -> LocalSessionInfo | None:
    """Return an active local Slider session owned by another PID, or None."""
    try:
        info = read_active_session()
    except ControlError:
        return None
    if info.pid == os.getpid():
        return None
    return info


def _open_trust_store(config: RemoteConfig) -> TrustStore | None:
    """Open the persistent trusted-MAC store unless disabled or running in --ephemeral mode."""
    if not config.use_trust_store or config.ephemeral:
        return None
    return TrustStore(config.trust_store_path) if config.trust_store_path else TrustStore.default()


def _try_attach_to_running_server(
    args: argparse.Namespace,
    launch_mode: str,
) -> bool:
    """Attach GUI or TUI to an already-running host Slider server so only one server/ydotoold runs."""
    if getattr(args, "daemon_child", False) or _requests_isolated_server_instance(args):
        return False
    existing = _detect_external_running_session()
    if existing is None:
        return False
    if launch_mode == "gui":
        logger.info(
            "Detected running Slider server (pid=%d, port=%d); attaching Qt GUI without starting a duplicate backend.",
            existing.pid,
            existing.port,
        )
        if not getattr(args, "gui", False):
            hide_own_win32_console_window()
        return bool(run_attached_qt_gui(existing))
    if launch_mode == "tui":
        logger.info(
            "Detected running Slider server (pid=%d, port=%d); attaching TUI without starting a duplicate backend.",
            existing.pid,
            existing.port,
        )
        from .ctl import HttpDaemonSource, LoopbackControlClient

        source = HttpDaemonSource(LoopbackControlClient(existing), no_qr=bool(args.no_qr))
        run_tui_loop(source)
        return True
    return False


# Backwards-compatible alias
_try_attach_gui_to_running_server = _try_attach_to_running_server


class _LiveRuntimeController:
    """Owns live server, backend, TLS, and mDNS handles so settings hot-reload without restart."""

    def __init__(
        self,
        *,
        server: SliderHTTPServer,
        config: RemoteConfig,
        backend: Any,
        actual_port: int,
        display_ip: str,
        pid: int,
        no_firewall_check: bool = False,
    ) -> None:
        self.server = server
        self.config = config
        self.backend = backend
        self.actual_port = actual_port
        self.display_ip = display_ip
        self.pid = pid
        self.no_firewall_check = no_firewall_check
        self.fw_session: TemporaryFirewallPort | None = None
        self.tls_session: TlsConfig | None = None
        self.mdns_session: MdnsResponder | None = None
        self.is_standby = False
        self._listener_active = True
        self._standby_needs_rebind = False
        self._lock = threading.Lock()
        self._rebound_threads: list[threading.Thread] = []

    def shutdown_async(self) -> None:
        cur_srv = self.server
        was_standby = self.is_standby
        with contextlib.suppress(Exception):
            cur_srv.state.event_bus.publish("server_status", {"status": "stopped"})
            if not was_standby:
                time.sleep(0.05)
        cur_srv.state.close()
        if not self._listener_active:
            return
        self._listener_active = False
        close_active = getattr(cur_srv, "close_active_connections", None)
        if callable(close_active):
            close_active()

        def _stop_listener() -> None:
            with contextlib.suppress(Exception):
                cur_srv.shutdown()
            with contextlib.suppress(Exception):
                cur_srv.close_socket_only()

        threading.Thread(target=_stop_listener, name="slider-shutdown", daemon=True).start()

    def stop_standby(self) -> dict[str, Any]:
        """Enter Standby: stop backend, overlay, mDNS & live sessions while keeping a minimal 503 responder."""
        with self._lock:
            if self.is_standby:
                return {"ok": True, "standby": True}
            self.is_standby = True
            cur_srv = self.server
            state = cur_srv.state
            state.is_standby = True
            with contextlib.suppress(Exception):
                state.event_bus.publish("server_status", {"status": "standby"})
                time.sleep(0.05)
            remove_session_if_pid(self.pid)
            with contextlib.suppress(Exception):
                state.pointer.release_held_buttons()
            if state.overlay is not None:
                with contextlib.suppress(Exception):
                    state.overlay.stop()
            with contextlib.suppress(Exception):
                state.set_remote_audio_enabled(False)
            with contextlib.suppress(Exception):
                state.presence.close()
            close_active = getattr(cur_srv, "close_active_connections", None)
            if callable(close_active):
                with contextlib.suppress(Exception):
                    close_active()
            if self.mdns_session is not None:
                with contextlib.suppress(Exception):
                    self.mdns_session.stop()
                self.mdns_session = None
            with contextlib.suppress(Exception):
                self.backend.stop()
            logger.info(
                "Slider server entered Standby mode (backend, overlay, mDNS stopped; 503 standby responder active)."
            )
            return {"ok": True, "standby": True}

    def start_from_standby(self) -> dict[str, Any]:
        """Restart the input backend, mDNS & listener (if needed) cleanly from Standby mode."""
        with self._lock:
            state = self.server.state
            if not self.is_standby:
                return {"ok": True, "standby": False, "url": state.invite_url}
            cfg = self.config
            new_backend = create_backend(cfg.backend, auto_start_daemon=cfg.auto_start_daemon)
            new_backend.start()
            state.swap_backend(new_backend)
            self.backend = new_backend
            if state.overlay is not None:
                state.overlay.reset_for_resume(enabled=cfg.enable_overlay)

            if self._listener_active and not self._standby_needs_rebind:
                cur_srv = self.server
                scheme = "https" if cur_srv.is_tls else "http"
                new_url = (
                    f"{scheme}://{format_host_for_url(self.display_ip)}:{self.actual_port}/{cfg.token}/"
                )
                state.invite_url = new_url
                state.is_standby = False
                self.is_standby = False
                self.mdns_session = _setup_optional_mdns(
                    cfg, cur_srv, self.display_ip, self.actual_port, scheme
                )
                if not cfg.ephemeral:
                    _persist_runtime_session(
                        server=cur_srv,
                        config=cfg,
                        pid=self.pid,
                        actual_port=self.actual_port,
                        invite_url=new_url,
                    )
                state.notify_state_changed(invalidate_preview=True)
                with contextlib.suppress(Exception):
                    state.event_bus.publish("server_status", {"status": "running"})
                logger.info(
                    "Slider server resumed from Standby on %s",
                    mask_token_in_text(new_url, cfg.token),
                )
                return {"ok": True, "standby": False, "url": new_url}

            # Listener was never started (--no-auto-start) or host/port/TLS changed in Standby -> bind fresh.
            if self._listener_active:
                old_srv = self.server
                old_tls = self.tls_session
                old_fw = self.fw_session
                self.tls_session = None
                self.fw_session = None
                self._listener_active = False
                with contextlib.suppress(Exception):
                    old_srv.shutdown()
                    old_srv.close_socket_only()
                if old_tls is not None:
                    with contextlib.suppress(Exception):
                        old_tls.cleanup()
                if old_fw is not None:
                    with contextlib.suppress(Exception):
                        old_fw.close()

            state.is_standby = False
            bind_port = 0 if cfg.random_port else cfg.port
            try:
                new_srv = SliderHTTPServer((cfg.host, bind_port), state)
            except OSError:
                state.is_standby = True
                with contextlib.suppress(Exception):
                    new_backend.stop()
                raise
            new_display_ip = detect_local_ip() if cfg.host in ("0.0.0.0", "::", "") else cfg.host
            try:
                new_tls_session = _configure_optional_tls(cfg, new_srv, new_display_ip)
            except Exception:
                state.is_standby = True
                with contextlib.suppress(Exception):
                    new_srv.close_socket_only()
                with contextlib.suppress(Exception):
                    new_backend.stop()
                raise
            new_actual_port = new_srv.server_address[1]
            new_scheme = "https" if new_srv.is_tls else "http"
            new_url = (
                f"{new_scheme}://{format_host_for_url(new_display_ip)}:{new_actual_port}/{cfg.token}/"
            )
            t = threading.Thread(target=new_srv.serve_forever, name="slider-http-resume", daemon=True)
            t.start()
            self._rebound_threads.append(t)
            self.server = new_srv
            self.tls_session = new_tls_session
            self.actual_port = new_actual_port
            self.display_ip = new_display_ip
            self._listener_active = True
            self._standby_needs_rebind = False
            state.invite_url = new_url
            self.mdns_session = _setup_optional_mdns(
                cfg, new_srv, new_display_ip, new_actual_port, new_scheme
            )
            if not cfg.ephemeral:
                _persist_runtime_session(
                    server=new_srv,
                    config=cfg,
                    pid=self.pid,
                    actual_port=self.actual_port,
                    invite_url=new_url,
                )
            candidate_fw = (
                None if self.no_firewall_check else TemporaryFirewallPort(cfg.host, new_actual_port)
            )
            if configure_server_firewall(candidate_fw, new_actual_port, skip=self.no_firewall_check):
                self.fw_session = candidate_fw
            _record_firewall_status(state, candidate_fw, new_actual_port, skipped=self.no_firewall_check)
            self.is_standby = False
            state.notify_state_changed(invalidate_preview=True)
            with contextlib.suppress(Exception):
                state.event_bus.publish("server_status", {"status": "running"})
            logger.info(
                "Slider server resumed from Standby on %s",
                mask_token_in_text(new_url, cfg.token),
            )
            return {"ok": True, "standby": False, "url": new_url}

    def _reload_deck_if_needed(self, state: Any, opts: dict[str, Any], applied: list[str]) -> None:
        deck_path = str(opts.get("deck_path") or "").strip()
        if not deck_path or deck_path == (self.config.deck_path or ""):
            return
        loaded_deck = load_deck(Path(deck_path).expanduser())
        if state.presentation is not None:
            old_deck = state.presentation.deck
            state.presentation.deck = loaded_deck
            state.presentation.update_bounds(total_slides=loaded_deck.total_slides)
            if old_deck is not None:
                with contextlib.suppress(Exception):
                    old_deck.close()
        self.config.deck_path = deck_path
        applied.append("deck")

    def _swap_backend_if_needed(self, state: Any, opts: dict[str, Any], applied: list[str]) -> None:
        want_backend = str(opts.get("backend") or "").strip().lower()
        want_auto_daemon = not bool(opts.get("no_auto_daemon", opts.get("no_ydotoold", False)))
        if not want_backend or (
            want_backend == self.config.backend and want_auto_daemon == self.config.auto_start_daemon
        ):
            return
        new_backend = create_backend(want_backend, auto_start_daemon=want_auto_daemon)
        new_backend.start()
        state.swap_backend(new_backend)
        self.backend = new_backend
        self.config.auto_start_daemon = want_auto_daemon
        applied.append("backend")

    def _rebind_listener_if_needed(
        self, state: Any, opts: dict[str, Any], applied: list[str]
    ) -> tuple[bool, bool]:
        """Rebind host/port if changed; save TLS changes for restart without dropping live sockets.

        Returns ``(rebound, restart_required)``.
        """
        cfg = self.config
        new_host = str(opts.get("host") or cfg.host).strip() or cfg.host
        new_random_port = bool(opts.get("random_port", cfg.random_port))
        new_port = 0 if new_random_port else int(opts.get("port", self.actual_port))
        new_tls = bool(opts.get("tls", cfg.tls))
        new_cert = str(opts.get("tls_cert") or "").strip() or None
        new_key = str(opts.get("tls_key") or "").strip() or None

        tls_changed = new_tls != cfg.tls or new_cert != cfg.tls_cert or new_key != cfg.tls_key
        addr_changed = (
            new_host != cfg.host
            or (not new_random_port and new_port != self.actual_port)
            or new_random_port != cfg.random_port
        )
        if not tls_changed and not addr_changed:
            return False, False

        cfg.tls = new_tls
        cfg.tls_cert = new_cert
        cfg.tls_key = new_key
        if tls_changed and not addr_changed:
            # Browsers cannot downgrade/upgrade an active TLS socket in-place on the same port;
            # save the preference and let Stop Server -> Start Server apply it cleanly.
            applied.append("tls_restart_required")
            return False, True

        cfg.host = new_host
        cfg.port = new_port
        cfg.random_port = new_random_port
        new_srv = SliderHTTPServer((new_host, new_port), state)
        new_display_ip = detect_local_ip() if new_host in ("0.0.0.0", "::", "") else new_host
        new_tls_session = _configure_optional_tls(cfg, new_srv, new_display_ip)
        new_actual_port = new_srv.server_address[1]
        new_scheme = "https" if new_srv.is_tls else "http"
        new_url = f"{new_scheme}://{format_host_for_url(new_display_ip)}:{new_actual_port}/{cfg.token}/"
        t = threading.Thread(target=new_srv.serve_forever, name="slider-http-rebind", daemon=True)
        t.start()
        self._rebound_threads.append(t)
        old_srv = self.server
        old_tls = self.tls_session
        old_port = self.actual_port
        self.server = new_srv
        self.tls_session = new_tls_session
        self.actual_port = new_actual_port
        self.display_ip = new_display_ip
        state.invite_url = new_url
        if new_actual_port != old_port:
            if self.fw_session is not None:
                with contextlib.suppress(Exception):
                    self.fw_session.close()
                self.fw_session = None
            candidate_fw = (
                None if self.no_firewall_check else TemporaryFirewallPort(new_host, new_actual_port)
            )
            if configure_server_firewall(candidate_fw, new_actual_port, skip=self.no_firewall_check):
                self.fw_session = candidate_fw
            _record_firewall_status(state, candidate_fw, new_actual_port, skipped=self.no_firewall_check)
        if not cfg.ephemeral:
            _persist_runtime_session(
                server=new_srv,
                config=cfg,
                pid=self.pid,
                actual_port=self.actual_port,
                invite_url=new_url,
            )

        def _retire_old_listener() -> None:
            time.sleep(0.05)
            with contextlib.suppress(Exception):
                old_srv.shutdown()
                old_srv.close_socket_only()
            if old_tls is not None:
                with contextlib.suppress(Exception):
                    old_tls.cleanup()

        threading.Thread(target=_retire_old_listener, name="slider-retire-listener", daemon=True).start()
        applied.append("listener_rebind")
        return True, False

    def _apply_standby_config_opts(self, opts: dict[str, Any]) -> None:
        cfg = self.config
        if opts.get("host"):
            new_h = str(opts["host"]).strip() or cfg.host
            if new_h != cfg.host:
                self._standby_needs_rebind = True
            cfg.host = new_h
        if "random_port" in opts:
            new_rp = bool(opts["random_port"])
            if new_rp != cfg.random_port:
                self._standby_needs_rebind = True
            cfg.random_port = new_rp
        if opts.get("port") is not None and not cfg.random_port:
            new_p = int(opts["port"])
            if new_p != cfg.port:
                self._standby_needs_rebind = True
            cfg.port = new_p
        if "tls" in opts:
            new_tls = bool(opts["tls"])
            if new_tls != cfg.tls:
                self._standby_needs_rebind = True
            cfg.tls = new_tls
        if "tls_cert" in opts:
            new_cert = str(opts.get("tls_cert") or "").strip() or None
            if new_cert != cfg.tls_cert:
                self._standby_needs_rebind = True
            cfg.tls_cert = new_cert
        if "tls_key" in opts:
            new_key = str(opts.get("tls_key") or "").strip() or None
            if new_key != cfg.tls_key:
                self._standby_needs_rebind = True
            cfg.tls_key = new_key
        if opts.get("backend"):
            cfg.backend = str(opts["backend"]).strip().lower()
        if "no_auto_daemon" in opts or "no_ydotoold" in opts:
            cfg.auto_start_daemon = not bool(opts.get("no_auto_daemon", opts.get("no_ydotoold", False)))
        if opts.get("mdns_name"):
            cfg.mdns_name = str(opts["mdns_name"]).strip() or "slider"
        if "no_mdns" in opts:
            cfg.enable_mdns = not bool(opts["no_mdns"])
        elif "enable_mdns" in opts:
            cfg.enable_mdns = bool(opts["enable_mdns"])

    def hot_reload(self, opts: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            state = self.server.state
            res = state.apply_live_runtime_options(opts)
            applied = list(res.get("applied") or [])
            self._reload_deck_if_needed(state, opts, applied)
            if self.is_standby:
                self._apply_standby_config_opts(opts)
                return {
                    "ok": True,
                    "applied": applied,
                    "url": state.invite_url,
                    "rebound": False,
                    "standby": True,
                }
            self._swap_backend_if_needed(state, opts, applied)
            rebound, restart_required = self._rebind_listener_if_needed(state, opts, applied)
            want_mdns_enabled = (
                not bool(opts["no_mdns"])
                if "no_mdns" in opts
                else bool(opts.get("enable_mdns", self.config.enable_mdns))
            )
            want_mdns = str(opts.get("mdns_name") or self.config.mdns_name).strip() or "slider"
            if (
                want_mdns != self.config.mdns_name
                or want_mdns_enabled != self.config.enable_mdns
                or rebound
            ):
                self.config.mdns_name = want_mdns
                self.config.enable_mdns = want_mdns_enabled
                if self.mdns_session is not None:
                    with contextlib.suppress(Exception):
                        self.mdns_session.stop()
                    self.mdns_session = None
                state.mdns_url = ""
                scheme_now = "https" if self.server.is_tls else "http"
                self.mdns_session = _setup_optional_mdns(
                    self.config, self.server, self.display_ip, self.actual_port, scheme_now
                )
                if self.mdns_session is None:
                    state.set_mdns_responder(None)
                applied.append("mdns")
            state.notify_state_changed(invalidate_preview=False)
            out: dict[str, Any] = {
                "ok": True,
                "applied": applied,
                "url": state.invite_url,
                "rebound": rebound,
                "restart_required": restart_required,
            }
            if restart_required:
                out["restart_reason"] = (
                    "TLS setting saved. Stop and start the server to apply encryption changes "
                    "(connected clients will need the updated HTTP/HTTPS link)."
                )
            return out


def _start_input_backend(config: RemoteConfig, deck: PresentationDeck | None) -> Any | None:
    """Create and start the OS input backend, printing a clean error and closing *deck* on failure."""
    try:
        backend = create_backend(config.backend, auto_start_daemon=config.auto_start_daemon)
        backend.start()
        return backend
    except BackendError as exc:
        if deck is not None:
            deck.close()
        logger.error("Backend error: %s", exc)
        print(f"Backend error: {exc}", file=sys.stderr)
        return None


def _acquire_host_instance_lock(
    args: argparse.Namespace, config: RemoteConfig, launch_mode: str
) -> tuple[SingleInstanceLock | None, bool]:
    """Acquire exclusive host lock; return ``(lock, attached_to_existing)``."""
    if _requests_isolated_server_instance(args) or config.ephemeral:
        return None, False
    candidate_lock = SingleInstanceLock()
    if candidate_lock.acquire():
        return candidate_lock, False
    time.sleep(0.15)
    if _try_attach_to_running_server(args, launch_mode):
        return None, True
    holder = candidate_lock.holder_pid()
    logger.warning(
        "Another Slider host instance (pid=%s) holds the instance lock; continuing cleanly.",
        holder or "unknown",
    )
    return None, False


def _bind_http_server(
    *,
    config: RemoteConfig,
    backend: Any,
    use_tui: bool,
    presentation_state: PresentationState,
    window_inspector: WindowInspector,
    trust_store: TrustStore | None,
    early_log_buffer: LogBufferHandler,
    deck: PresentationDeck | None,
    instance_lock: SingleInstanceLock | None,
) -> SliderHTTPServer | None:
    """Bind the HTTP server or release backend/deck/lock cleanly on OSError."""
    try:
        return create_server(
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
        if instance_lock is not None:
            instance_lock.release()
        port_desc = "random port" if config.random_port else config.port
        logger.error("Server bind failed on %s:%s: %s", config.host, port_desc, exc)
        print(f"Failed to bind server on {config.host}:{port_desc}: {exc}", file=sys.stderr)
        return None


def _prepare_runtime_subsystems(
    config: RemoteConfig, instance_lock: SingleInstanceLock | None
) -> tuple[PresentationDeck | None, WindowInspector, PresentationState, Any] | int:
    """Build deck/window/presentation components and start the OS input backend."""
    try:
        deck, window_inspector, presentation_state = _build_presentation_components(config)
    except DeckError as exc:
        if instance_lock is not None:
            instance_lock.release()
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
    backend = _start_input_backend(config, deck)
    if backend is None:
        if instance_lock is not None:
            instance_lock.release()
        return 1
    return deck, window_inspector, presentation_state, backend


def _handle_background_launch(args: argparse.Namespace, raw_argv: list[str]) -> int | None:
    """Handle ``-d/--background`` (including silent daemon + attached GUI for ``--gui -d``)."""
    if not (args.background and not args.daemon_child):
        return None
    if getattr(args, "gui", False):
        rc = launch_background_server(raw_argv, no_qr=True, quiet=True)
        if rc != 0:
            return rc
        try:
            sess = read_active_session()
        except ControlError as exc:
            print(f"Background server started, but could not attach GUI: {exc}", file=sys.stderr)
            return 1
        if not run_attached_qt_gui(sess):
            print(
                "[GUI] PySide6 unavailable; daemon is running in the background (`slider attach` or `slider stop`).",
                file=sys.stderr,
            )
            return 1
        return 0
    return launch_background_server(raw_argv, no_qr=bool(args.no_qr))


def _activate_initial_listener(
    *,
    rt: _LiveRuntimeController,
    args: argparse.Namespace,
    config: RemoteConfig,
    server: SliderHTTPServer,
    backend: Any,
    start_in_standby: bool,
) -> str | int:
    """Configure TLS/mDNS/session/firewall or place the server into Standby; return URL or exit code."""
    if start_in_standby:
        rt.is_standby = True
        rt._listener_active = False
        server.state.is_standby = True
        with contextlib.suppress(Exception):
            server.close_socket_only()
        with contextlib.suppress(Exception):
            backend.stop()
        scheme = "https" if (config.tls or config.tls_cert) else "http"
        url = f"{scheme}://{format_host_for_url(rt.display_ip)}:{rt.actual_port}/{config.token}/"
        server.state.invite_url = url
        logger.info("Qt GUI started in Standby mode (auto_start_server=False).")
        return url
    try:
        rt.tls_session = _configure_optional_tls(
            config,
            server,
            rt.display_ip,
            strict=bool(getattr(args, "tls", False) or config.tls_cert),
        )
    except TlsError as exc:
        logger.error("TLS error: %s", exc)
        print(f"TLS error: {exc}", file=sys.stderr)
        return 2
    scheme = "https" if server.is_tls else "http"
    url = f"{scheme}://{format_host_for_url(rt.display_ip)}:{rt.actual_port}/{config.token}/"
    server.state.invite_url = url
    rt.mdns_session = _setup_optional_mdns(config, server, rt.display_ip, rt.actual_port, scheme)
    if not config.ephemeral:
        _persist_runtime_session(
            server=server,
            config=config,
            pid=rt.pid,
            actual_port=rt.actual_port,
            invite_url=url,
        )
    candidate_fw = None if args.no_firewall_check else TemporaryFirewallPort(config.host, rt.actual_port)
    if configure_server_firewall(candidate_fw, rt.actual_port, skip=bool(args.no_firewall_check)):
        rt.fw_session = candidate_fw
    _record_firewall_status(
        server.state, candidate_fw, rt.actual_port, skipped=bool(args.no_firewall_check)
    )
    logger.info(
        "Server listening on %s (mode=%s, backend=%s, ip_lock=%s, admin=%s)",
        mask_token_in_text(url, config.token),
        config.mode,
        backend.name,
        "on" if config.lock_ip else "off",
        config.admin_mode,
    )
    return url


def _record_firewall_status(
    state: Any,
    firewall: TemporaryFirewallPort | None,
    port: int,
    *,
    skipped: bool = False,
) -> None:
    setter = getattr(state, "set_firewall_status", None)
    if not callable(setter):
        return
    if skipped or firewall is None:
        setter(state="skipped", opened=False, failed=False, port=port)
        return
    res = getattr(firewall, "last_result", None)
    if res is None:
        setter(state="inactive", opened=False, failed=False, port=port)
        return
    if res.opened:
        setter(
            state="opened" if res.manager else "inactive",
            opened=bool(res.manager),
            failed=False,
            manager=res.manager or "",
            port=port,
            command=res.open_command,
        )
        return
    setter(
        state="failed",
        opened=False,
        failed=True,
        manager=res.manager or "firewall",
        port=port,
        reason=res.reason,
        command=res.open_command,
        message=res.fallback_message,
    )


def _should_start_gui_in_standby(launch_mode: str, config: RemoteConfig) -> bool:
    if launch_mode != "gui" or config.ephemeral:
        return False
    from .qt_gui.theme import load_gui_preferences

    return not load_gui_preferences(ephemeral=False).auto_start_server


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
    bg_rc = _handle_background_launch(args, raw_argv)
    if bg_rc is not None:
        return bg_rc

    qt_cap = detect_qt_capability()
    launch_mode = detect_launch_mode(
        args,
        has_display=qt_cap.has_display,
        has_pyside6=qt_cap.has_pyside6,
    )
    use_tui = launch_mode == "tui"
    if _try_attach_to_running_server(args, launch_mode):
        return 0

    instance_lock, attached_existing = _acquire_host_instance_lock(args, config, launch_mode)
    if attached_existing:
        return 0

    subsystems = _prepare_runtime_subsystems(config, instance_lock)
    if isinstance(subsystems, int):
        return subsystems
    deck, window_inspector, presentation_state, backend = subsystems

    trust_store = _open_trust_store(config)
    server = _bind_http_server(
        config=config,
        backend=backend,
        use_tui=use_tui,
        presentation_state=presentation_state,
        window_inspector=window_inspector,
        trust_store=trust_store,
        early_log_buffer=early_log_buffer,
        deck=deck,
        instance_lock=instance_lock,
    )
    if server is None:
        return 1

    rt = _LiveRuntimeController(
        server=server,
        config=config,
        backend=backend,
        actual_port=server.server_address[1],
        display_ip=detect_local_ip() if config.host in ("0.0.0.0", "::", "") else config.host,
        pid=os.getpid(),
        no_firewall_check=bool(args.no_firewall_check),
    )

    server.state.on_shutdown_requested = rt.shutdown_async
    server.state.on_hot_reload_requested = rt.hot_reload

    def _on_token_rotated(_new_tok: str, new_url: str) -> None:
        if not config.ephemeral and not rt.is_standby:
            _persist_runtime_session(
                server=rt.server,
                config=config,
                pid=rt.pid,
                actual_port=rt.actual_port,
                invite_url=new_url or rt.server.state.invite_url,
            )

    server.state.on_token_rotated = _on_token_rotated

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
            pid=rt.pid,
            server=rt.server,
            backend=rt.backend,
            tls_session=rt.tls_session,
            fw_session=rt.fw_session,
            mdns_session=rt.mdns_session,
            actual_port=rt.actual_port,
        )
        if instance_lock is not None:
            instance_lock.release()

    start_in_standby = _should_start_gui_in_standby(launch_mode, config)
    previous_sigterm, previous_sighup, win32_ctrl_handle = _install_stop_signals(_cleanup_once)
    try:
        url_or_rc = _activate_initial_listener(
            rt=rt,
            args=args,
            config=config,
            server=server,
            backend=backend,
            start_in_standby=start_in_standby,
        )
        if isinstance(url_or_rc, int):
            return url_or_rc
        _run_foreground_interface(
            args=args,
            config=config,
            server=server,
            backend_name=backend.name,
            url=url_or_rc,
            display_ip=rt.display_ip,
            tls_session=rt.tls_session,
            launch_mode=launch_mode,
            shutdown_async=rt.shutdown_async,
            hot_reload_fn=rt.hot_reload,
            standby_fns=(rt.stop_standby, rt.start_from_standby, lambda: rt.is_standby),
            start_in_standby=start_in_standby,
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
        print("Note: Only loopback IP detected; connect to Wi-Fi or your phone's hotspot for access.")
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
            f"persistent Local CA via {tls_session.tls_backend}"
            if tls_session.is_local_ca
            else (
                f"ephemeral self-signed via {tls_session.tls_backend}"
                if tls_session.is_self_signed
                else "custom PEM"
            )
        )
        print(f"TLS ({cert_kind}): SHA-256 {tls_session.sha256_fingerprint}")
        if tls_session.is_self_signed and sys.platform == "win32":
            trust_target = tls_session.ca_cert_path or tls_session.cert_path
            print(format_windows_trust_instructions(trust_target))

    if not no_qr:
        qr = render_terminal_qr(url)
        if qr:
            print("\nScan QR code:")
            print(qr)

    print("\nWaiting for connection... Press Ctrl+C to stop.", flush=True)
