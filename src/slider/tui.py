"""Zero-dependency cross-platform Interactive Terminal UI (controller and event loop)."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import os
import shlex
import time
from typing import Any
import webbrowser

from . import format_version
from ._search import matches_query, normalize_search_mode
from ._security import sanitize_terminal_text
from .backends.base import copy_text_to_clipboard
from .log_buffer import LOG_LEVELS
from .network import render_terminal_qr, supports_unicode_blocks
from .tui_console import (
    _BG_ACCENT,
    _BG_BADGE_GREEN,
    _BG_TAB,
    _BOLD,
    _CYAN,
    _DIM,
    _RESET,
    _YELLOW,
    _ansi_len,
    _clip_line,
    _ConsoleIO,
    _display_width,
    _SilencedStreamHandlers,
    _strip_ansi,
)
from .tui_logs import _PagedLogWindow
from .tui_source import DirectStateSource, TuiDataSource
from .tui_views import (
    _TAB_HOTKEYS,
    _TAB_ORDER,
    _TABS,
    _ConfirmPrompt,
    build_control_rows,
    build_logs_header,
    format_log_entry,
    overlay_confirm_dialog,
    overlay_help_dialog,
    render_clients_view,
    render_controls_view,
    render_footer_prompt,
    render_info_view,
)

__all__ = [
    "DirectStateSource",
    "SliderTUI",
    "TuiDataSource",
    "_ConsoleIO",
    "_PagedLogWindow",
    "_SilencedStreamHandlers",
    "_ansi_len",
    "_clip_line",
    "_display_width",
    "_strip_ansi",
    "run_tui_loop",
]


class SliderTUI:
    """Interactive terminal dashboard: Info/QR <-> Live Logs <-> Clients + Command Bar."""

    def __init__(
        self,
        source: TuiDataSource,
        *,
        initial_view: str = "info",
        browser_opener: Callable[[str], Any] = webbrowser.open,
        clipboard_fn: Callable[[str], bool] = copy_text_to_clipboard,
        unicode_blocks: bool | None = None,
    ) -> None:
        self.source = source
        self.view = initial_view if initial_view in _TAB_ORDER else "info"
        self.log_level = "ALL"
        self.log_query = ""
        self.client_query = ""
        self.search_mode = "regular"
        self.log_wrap = True
        self.log_x_offset = 0
        self.log_scroll_offset = 0
        self.log_has_older = False
        self.log_has_newer = False
        self.log_total_count = 0
        self._log_nav_request: str | None = None
        self._last_log_width = 80
        self._last_log_mod_w = 12
        self._last_log_total_rows = 0
        self._last_log_list_rows = 24
        self._last_entry_row_counts: dict[int, int] = {}
        self._last_bottom_anchor_seq: int = 0
        self._pending_wrap_anchor_seq: int = 0
        self.show_help_overlay: bool = False
        self.help_scroll_offset: int = 0
        self._search_prev_query: str = ""
        self.selected_client_idx = 0
        self.selected_control_idx = 0
        self._last_snapshot: dict[str, Any] = {}
        self.command_active = False
        self.search_active = False
        self.pending_confirm: _ConfirmPrompt | None = None
        self.command_buf = ""
        self.status_message = ""
        self.status_expires_at = 0.0
        self._browser_opener = browser_opener
        self._clipboard_fn = clipboard_fn
        self._unicode = supports_unicode_blocks() if unicode_blocks is None else unicode_blocks
        self._cached_qr_url = ""
        self._cached_qr_lines: list[str] = []
        self._qr_modes: tuple[str, ...] = (
            "session",
            "admin",
            "presenter",
            "moderator",
            "viewer",
            "one_use",
        )
        self._qr_mode_idx: int = 0
        self._one_use_qr_url: str = ""
        self._last_client_count = -1
        self._last_locked_ip = ""
        self._should_exit = False
        self._detached = False

    @property
    def detached(self) -> bool:
        return self._detached

    def set_toast(self, msg: str, *, ttl_s: float = 5.0) -> None:
        self.status_message = msg
        self.status_expires_at = time.monotonic() + ttl_s

    def _reset_log_scroll(self) -> None:
        self.log_scroll_offset = 0
        if self.log_has_newer:
            self._log_nav_request = "live"

    def _step_tab(self, delta: int) -> bool:
        idx = _TAB_ORDER.index(self.view) if self.view in _TAB_ORDER else 0
        self.view = _TAB_ORDER[(idx + delta) % len(_TAB_ORDER)]
        if self.view == "logs":
            self._reset_log_scroll()
        return True

    def _filter_logs(self, logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        query = self.log_query.strip()
        if not query:
            return logs
        fuzzy = self.search_mode == "fuzzy"
        return [
            entry
            for entry in logs
            if matches_query(
                query,
                f"{entry.get('ts', '')} {entry.get('level', '')} "
                f"{entry.get('logger', '')} {entry.get('message', '')}",
                fuzzy=fuzzy,
            )[0]
        ]

    def _filter_clients(self, clients: list[dict[str, Any]]) -> list[dict[str, Any]]:
        query = self.client_query.strip()
        if not query:
            return clients
        fuzzy = self.search_mode == "fuzzy"
        scored: list[tuple[int, dict[str, Any]]] = []
        for client in clients:
            hay = " ".join(
                str(client.get(k) or "")
                for k in ("display_name", "ip", "hostname", "mac", "mac_vendor", "role", "last_action")
            )
            matched, score = matches_query(query, hay, fuzzy=fuzzy)
            if matched:
                scored.append((score, client))
        if fuzzy:
            scored.sort(key=lambda item: item[0], reverse=True)
        return [c for _score, c in scored]

    def _toggle_search_mode(self) -> str:
        self.search_mode = "fuzzy" if self.search_mode == "regular" else "regular"
        if self.view == "logs":
            self.log_scroll_offset = 0
            self._log_nav_request = "live"
        return f"Search mode: {self.search_mode.upper()}"

    def _get_qr_lines(self, url: str) -> list[str]:
        if not url or self.source.no_qr:
            return []
        if url != self._cached_qr_url:
            rendered = render_terminal_qr(url, unicode_blocks=self._unicode)
            self._cached_qr_url = url
            self._cached_qr_lines = rendered.splitlines() if rendered else []
        return self._cached_qr_lines

    def _resolve_active_qr(self, snap: dict[str, Any]) -> tuple[str, str]:
        mode = self._qr_modes[self._qr_mode_idx % len(self._qr_modes)]
        base_url = str(snap.get("invite_url") or self.source.remote_url)
        raw_links = snap.get("role_links")
        role_links: dict[str, Any] = raw_links if isinstance(raw_links, dict) else {}
        if mode == "admin":
            return "QR: Admin", str(role_links.get("admin") or f"{base_url.rstrip('/')}/admin")
        if mode == "presenter" and role_links.get("presenter"):
            return "QR: Co-Presenter", str(role_links["presenter"])
        if mode == "moderator" and role_links.get("moderator"):
            return "QR: Moderator", str(role_links["moderator"])
        if mode == "viewer" and role_links.get("viewer"):
            return "QR: Viewer (Q&A)", str(role_links["viewer"])
        if mode == "one_use" and self._one_use_qr_url:
            return "QR: 1-Use Invite", self._one_use_qr_url
        return "Scan on Phone", base_url

    def _cycle_qr_mode(self) -> str:
        self._qr_mode_idx = (self._qr_mode_idx + 1) % len(self._qr_modes)
        mode = self._qr_modes[self._qr_mode_idx]
        if mode == "one_use":
            creator = getattr(self.source, "create_one_use_invite", None)
            if callable(creator):
                self._one_use_qr_url = str(creator(role="presenter"))
                return "QR switched to 1-Use Invite (valid 2m)."
            self._qr_mode_idx = 0
            return "QR switched to Session URL."
        labels = {
            "session": "Session URL",
            "admin": "Admin Invite",
            "presenter": "Co-Presenter Invite",
            "moderator": "Moderator Invite",
            "viewer": "Viewer Invite",
        }
        return f"QR switched to {labels.get(mode, mode)}."

    def _dispatch_search_command(self, cmd: str, args: list[str]) -> str | None:
        if cmd in ("filter", "search"):
            q = " ".join(args).strip()
            if self.view == "clients":
                self.client_query = q
                self.selected_client_idx = 0
                return (
                    f"Filtering clients for {self.client_query!r} ({self.search_mode})."
                    if self.client_query
                    else "Cleared client search filter."
                )
            self.log_query = q
            self.view = "logs"
            self.log_scroll_offset = 0
            return (
                f"Filtering logs for {self.log_query!r} ({self.search_mode})."
                if self.log_query
                else "Cleared log search filter."
            )
        if cmd in ("search-mode", "search_mode", "fuzzy"):
            if cmd == "fuzzy" and not args:
                return self._toggle_search_mode()
            self.search_mode = normalize_search_mode(args[0] if args else None)
            self.log_scroll_offset = 0
            self._log_nav_request = "live"
            return f"Search mode set to {self.search_mode.upper()}."
        return None

    def _dispatch_view_command(self, cmd: str, args: list[str]) -> str | None:
        search_res = self._dispatch_search_command(cmd, args)
        if search_res is not None:
            return search_res
        if cmd in ("help", "h", "?"):
            self.show_help_overlay = True
            return "Help & Commands: press Esc, Enter, or q to close."
        self.show_help_overlay = False
        if cmd in ("info", "qr"):
            self.view = "info"
            if args:
                target = args[0].strip().lower()
                alias_map = {"once": "one_use", "1use": "one_use", "co-presenter": "presenter"}
                resolved = alias_map.get(target, target)
                if resolved in self._qr_modes:
                    self._qr_mode_idx = self._qr_modes.index(resolved)
                    if resolved == "one_use":
                        creator = getattr(self.source, "create_one_use_invite", None)
                        if callable(creator):
                            self._one_use_qr_url = str(creator(role="presenter"))
                    return f"QR set to {resolved}."
            return "Switched to Info & QR view."
        if cmd in ("logs", "log"):
            self.view = "logs"
            self.log_scroll_offset = 0
            if args:
                lvl = args[0].upper()
                if lvl not in LOG_LEVELS:
                    return f"Unknown log level {args[0]!r}."
                self.log_level = lvl
            return f"Showing Logs view ({self.log_level})."
        if cmd in ("clients", "devices"):
            self.view = "clients"
            return "Showing Clients view."
        if cmd in ("controls", "control", "settings"):
            self.view = "controls"
            return "Showing Host Controls view."
        if cmd in ("wrap", "nowrap"):
            next_wrap = cmd == "wrap"
            if next_wrap != self.log_wrap:
                if self.log_scroll_offset > 0 and self._last_bottom_anchor_seq > 0:
                    self._pending_wrap_anchor_seq = self._last_bottom_anchor_seq
                self.log_wrap = next_wrap
                self.log_x_offset = 0
            self.view = "logs"
            return f"Log line wrap: {'ON' if self.log_wrap else 'OFF'}."
        return None

    def _dispatch_security_command(self, cmd: str, args: list[str]) -> str | None:
        if cmd in ("export", "report"):
            exporter = getattr(self.source, "export_report", None)
            if not callable(exporter):
                return "Report export unavailable in detached mode."
            redact_pii = True
            positional: list[str] = []
            for tok in args:
                if tok.lower() in ("--no-redact", "--raw", "raw"):
                    redact_pii = False
                else:
                    positional.append(tok)
            fmt = positional[0].lower() if len(positional) >= 1 else "md"
            scope = positional[1].lower() if len(positional) >= 2 else "combined"
            out_path = positional[2] if len(positional) >= 3 else ""
            dest = exporter(fmt=fmt, scope=scope, redact_pii=redact_pii, output_path=out_path)
            return f"Exported {scope} report ({fmt}) to {dest}"
        if cmd in ("clear-ink", "panic-clear", "panic"):
            clearer = getattr(self.source, "panic_clear_overlay", None)
            if not callable(clearer):
                return "Overlay panic-clear unavailable in detached mode."
            removed = int(clearer())
            return f"Panic-cleared overlay & all slide paints ({removed} removed)."
        if cmd == "pin":
            toggler = getattr(self.source, "toggle_join_pin", None)
            if not callable(toggler):
                return "PIN toggle unavailable in detached mode."
            res = toggler()
            return f"Join PIN enabled: {res.get('pin')}" if res.get("enabled") else "Join PIN disabled."
        if cmd == "rotate":
            rotator = getattr(self.source, "rotate_token", None)
            if not callable(rotator):
                return "Token rotation unavailable in detached mode."
            kick = bool(args and args[0].strip().lower() in ("kick", "now", "hard"))
            self._one_use_qr_url = ""
            res = rotator(kick_guests=kick)
            return (
                f"Token rotated (kicked {res.get('kicked_guests', 0)} guest(s))."
                if kick
                else f"Token rotated ({res.get('grace_seconds', 60)}s grace)."
            )
        if cmd in ("debug-bundle", "bundle"):
            bundler = getattr(self.source, "export_debug_bundle", None)
            if not callable(bundler):
                return "Debug bundle export unavailable."
            dest = bundler(output_path=args[0] if args else "")
            return f"Exported debug bundle to {dest}"
        if cmd == "purge":
            purger = getattr(self.source, "purge_session_now", None)
            if not callable(purger):
                return "Session purge unavailable."
            purger()
            return "Purged session Q&A, annotations, and logs."
        return None

    def _parse_bool_toggle(self, feature: str, args: list[str]) -> bool:
        if args:
            tok = args[0].strip().lower()
            if tok in ("on", "true", "1", "yes", "enable"):
                return True
            if tok in ("off", "false", "0", "no", "disable"):
                return False
        snap = self.source.get_snapshot()
        rows = {r.item_id: r.active for r in build_control_rows(snap)}
        return not bool(rows.get(feature, False))

    def _dispatch_feature_command(self, cmd: str, args: list[str]) -> str | None:
        alias_map = {
            "qa": "qa",
            "qa-mod": "qa_mod",
            "qa_mod": "qa_mod",
            "reactions": "reactions",
            "paint": "paint",
            "handoff": "handoff",
            "rehearsal": "rehearsal",
            "audio": "audio",
            "clipboard": "clipboard",
            "mdns": "mdns",
            "mod-delegate": "mod_delegate",
        }
        if cmd == "privacy":
            if not args or args[0].lower() not in ("audio", "dnd"):
                return "Usage: privacy <audio|dnd> [on|off]"
            feat = "privacy_audio" if args[0].lower() == "audio" else "privacy_dnd"
            setter = getattr(self.source, "set_feature", None)
            if not callable(setter):
                return "Privacy controls unavailable."
            val = self._parse_bool_toggle(feat, args[1:])
            setter(feat, val)
            return f"Privacy {args[0].lower()}: {'ON' if val else 'OFF'}."
        if cmd in alias_map:
            feat = alias_map[cmd]
            setter = getattr(self.source, "set_feature", None)
            if not callable(setter):
                return f"Feature toggle '{feat}' unavailable."
            val = self._parse_bool_toggle(feat, args)
            setter(feat, val)
            return f"{cmd}: {'ON' if val else 'OFF'}."
        if cmd == "monitor":
            mon_fn = getattr(self.source, "set_monitor", None)
            if not callable(mon_fn):
                return "Monitor selection unavailable."
            if not args:
                return "Usage: monitor <auto|monitor_id>"
            return f"Display monitor set to {mon_fn(args[0])}."
        if cmd in ("auto-title", "auto_title", "autotitle"):
            at_fn = getattr(self.source, "set_auto_title_mode", None)
            if not callable(at_fn):
                return "Auto browser title setting unavailable."
            if not args:
                return "Usage: auto-title <off|deck|slide|auto>"
            return f"Auto browser title set to {at_fn(args[0])}."
        if cmd == "role":
            role_fn = getattr(self.source, "set_client_role", None)
            if not callable(role_fn) or len(args) < 2:
                return "Usage: role <ip> <presenter|moderator|viewer>"
            return str(role_fn(args[0], args[1]))
        if cmd in ("trust", "untrust"):
            trust_fn = getattr(self.source, "set_trusted_mac", None)
            if not callable(trust_fn) or not args:
                return f"Usage: {cmd} <mac> [label]"
            label = " ".join(args[1:]) if len(args) > 1 else ""
            return str(trust_fn(args[0], cmd == "trust", label))
        return None

    def _dispatch_room_access_command(self, cmd: str, args: list[str]) -> str | None:
        if cmd in ("mute", "unmute"):
            return (
                self.source.set_client_muted(args[0], cmd == "mute")
                if args
                else f"Usage: {cmd} <ip|all>"
            )
        if cmd in ("ban", "unban"):
            return self.source.set_client_banned(args[0], cmd == "ban") if args else f"Usage: {cmd} <ip>"
        if cmd == "kick":
            kick_fn = getattr(self.source, "kick_client", None)
            return str(kick_fn(args[0])) if (callable(kick_fn) and args) else "Usage: kick <ip>"
        if cmd in ("single", "multi", "ip-lock"):
            lock_fn = getattr(self.source, "set_lock_ip", None)
            if not callable(lock_fn):
                return "Room access control unavailable."
            want = (
                True
                if cmd == "single"
                else False
                if cmd == "multi"
                else ((args[0].lower() in ("on", "true", "1", "single")) if args else True)
            )
            applied = bool(lock_fn(want))
            return f"Room access set to {'Single-Client (IP lock ON)' if applied else 'Multi-Client (IP lock OFF)'}."
        if cmd in ("reset-admin", "reset_admin"):
            reset_fn = getattr(self.source, "reset_admin_claim", None)
            if not callable(reset_fn):
                return "Reset Admin unavailable."
            return f"Admin role claim reset (previous: {reset_fn() or 'none'})."
        if cmd == "unlock":
            return f"Released IP lock ({self.source.release_ip_lock() or 'none'})."
        return None

    def _dispatch_control_command(self, cmd: str, args: list[str]) -> str | None:
        for handler in (
            self._dispatch_security_command,
            self._dispatch_feature_command,
            self._dispatch_room_access_command,
        ):
            res = handler(cmd, args)
            if res is not None:
                return res
        if cmd == "status":
            snap = self.source.get_snapshot()
            clients = [c for c in snap.get("clients", []) if c.get("online") and c.get("role") != "host"]
            lock_status = snap.get("authorized_ip") or ("Waiting" if snap.get("lock_ip") else "Off")
            return (
                f"Mode: {snap.get('mode')} | Online: {len(clients)} "
                f"(WS {snap.get('ws_clients', 0)}) | Lock: {lock_status}"
            )
        if cmd == "mode":
            if not args:
                return "Usage: mode <presentation|remote|media|navigation|simple>"
            return f"Mode switched to '{self.source.set_mode(args[0])}'."
        if cmd == "policy":
            if not args:
                return "Usage: policy <allow|viewer|muted|reject>"
            return f"Join policy set to '{self.source.set_join_policy(args[0])}'."
        if cmd in ("open", "remote"):
            self._browser_opener(self.source.remote_url)
            return f"Opened {self.source.remote_url}"
        if cmd == "admin":
            self._browser_opener(self.source.admin_url)
            return f"Opened {self.source.admin_url}"
        if cmd == "copy":
            return (
                "Copied Remote URL to clipboard."
                if self._clipboard_fn(self.source.remote_url)
                else "Clipboard helper unavailable."
            )
        if cmd == "clear":
            cleared = self.source.clear_logs()
            self.log_scroll_offset = 0
            self.log_x_offset = 0
            self.log_has_older = False
            self.log_has_newer = False
            self._log_nav_request = "live"
            return f"Cleared {cleared} log entries."
        if cmd in ("detach", "d"):
            if not self.source.supports_detach:
                return "Detach only applies to 'slider attach'; use 'quit' to stop server."
            self._detached = True
            self._should_exit = True
            return "Detaching TUI (server continues running)."
        if cmd in ("q", "quit", "exit", "stop"):
            return self._run_quit_action()
        return None

    def execute_command(self, raw_line: str) -> str:
        """Execute a host/control command entered in the command bar or CLI."""
        stripped = raw_line.strip().lstrip(":/")
        if not stripped:
            return ""
        try:
            parts = [
                tok.strip('"').strip("'") if os.name == "nt" else tok
                for tok in shlex.split(stripped, posix=(os.name != "nt"))
            ]
        except ValueError as exc:
            return f"Parse error: {exc}"
        if not parts:
            return ""
        cmd, args = parts[0].lower(), parts[1:]
        try:
            res = self._dispatch_view_command(cmd, args)
            if res is not None:
                return res
            res = self._dispatch_control_command(cmd, args)
            if res is not None:
                return res
        except ValueError as exc:
            return f"Error: {exc}"
        except Exception as exc:
            return f"Command failed: {exc}"
        return f"Unknown command {cmd!r}. Type 'help'."

    def _ask_confirm(
        self,
        *,
        title: str,
        message: str,
        confirm_label: str,
        action: Callable[[], str],
    ) -> bool:
        self.pending_confirm = _ConfirmPrompt(
            title=title,
            message=message,
            confirm_label=confirm_label,
            action=action,
        )
        return True

    def _run_quit_action(self) -> str:
        self._should_exit = True
        self.source.request_shutdown()
        return "Stopping server..."

    def _submit_command_bar(self, raw_line: str) -> str:
        """Run `:command` from the interactive prompt, confirming destructive actions unless forced with `!`."""
        stripped = raw_line.strip().lstrip(":/")
        if not stripped:
            return ""
        try:
            parts = [
                tok.strip('"').strip("'") if os.name == "nt" else tok
                for tok in shlex.split(stripped, posix=(os.name != "nt"))
            ]
        except ValueError as exc:
            return f"Parse error: {exc}"
        if not parts:
            return ""

        raw_cmd = parts[0].lower()
        forced = raw_cmd.endswith("!")
        cmd = raw_cmd[:-1] if forced else raw_cmd
        args = parts[1:]

        if not forced and self._queue_destructive_confirm(cmd, args):
            return ""
        normalized = " ".join([cmd, *(shlex.quote(a) for a in args)])
        return self.execute_command(normalized)

    def _queue_destructive_confirm(self, cmd: str, args: list[str]) -> bool:
        if cmd in ("quit", "q", "exit", "stop"):
            target_desc = (
                "Stop background Slider server and exit?"
                if self.source.supports_detach
                else "Stop Slider server and disconnect all clients?"
            )
            return self._ask_confirm(
                title="Confirm Stop Server",
                message=target_desc,
                confirm_label="Stop server",
                action=self._run_quit_action,
            )
        if cmd == "ban" and args:
            ip = args[0]
            return self._ask_confirm(
                title="Confirm Ban",
                message=f"Ban client {ip} and drop its active connections?",
                confirm_label="Ban IP",
                action=lambda: self.execute_command(f"ban {shlex.quote(ip)}"),
            )
        if cmd == "clear":
            return self._ask_confirm(
                title="Confirm Clear Logs",
                message="Clear all buffered server log entries?",
                confirm_label="Clear logs",
                action=lambda: self.execute_command("clear"),
            )
        if cmd == "mute" and args and args[0].lower() == "all":
            return self._ask_confirm(
                title="Confirm Mute All",
                message="Mute input from all non-admin connected clients?",
                confirm_label="Mute all",
                action=lambda: self.execute_command("mute all"),
            )
        if cmd == "unlock":
            return self._ask_confirm(
                title="Confirm Release IP Lock",
                message="Release the current first-device IP lock so another phone can claim it?",
                confirm_label="Release lock",
                action=lambda: self.execute_command("unlock"),
            )
        if cmd == "purge":
            return self._ask_confirm(
                title="Confirm Purge Session Data",
                message="Immediately wipe Q&A, annotations, and server logs from this session?",
                confirm_label="Purge now",
                action=lambda: self.execute_command("purge"),
            )
        return False

    def _handle_confirm_key(self, key: str) -> bool:
        prompt = self.pending_confirm
        if prompt is None:
            return False
        if key in ("y", "Y"):
            self.pending_confirm = None
            try:
                msg = prompt.action()
                if msg:
                    self.set_toast(msg)
            except Exception as exc:
                self.set_toast(f"Action failed: {exc}")
            return True
        if key in ("n", "N", "ESC"):
            self.pending_confirm = None
            self.set_toast("Action cancelled.", ttl_s=3.0)
            return True
        return False

    def _sync_live_search(self) -> None:
        query = self.command_buf.strip()
        if self.view == "clients":
            self.client_query = query
            self.selected_client_idx = 0
        else:
            self.log_query = query
            self.log_scroll_offset = 0
            self._log_nav_request = "live"

    def _handle_input_key(self, key: str) -> bool:
        if key == "ESC":
            if self.search_active:
                if self.view == "clients":
                    self.client_query = self._search_prev_query
                    self.selected_client_idx = 0
                else:
                    self.log_query = self._search_prev_query
                    self.log_scroll_offset = 0
                    self._log_nav_request = "live"
            self.command_active = False
            self.search_active = False
            self.command_buf = ""
            return True
        if key == "ENTER":
            raw = self.command_buf
            was_search = self.search_active
            self.command_active = False
            self.search_active = False
            self.command_buf = ""
            if was_search:
                if self.view == "clients":
                    self.client_query = raw.strip()
                    self.selected_client_idx = 0
                    self.set_toast(
                        f"Client filter ({self.search_mode}): {self.client_query!r}"
                        if self.client_query
                        else "Cleared client search filter."
                    )
                    return True
                self.log_query = raw.strip()
                self.view = "logs"
                self.log_scroll_offset = 0
                self._log_nav_request = "live"
                self.set_toast(
                    f"Log filter ({self.search_mode}): {self.log_query!r}"
                    if self.log_query
                    else "Cleared log search filter."
                )
                return True
            msg = self._submit_command_bar(raw)
            if msg:
                self.set_toast(msg)
            return True
        if key == "BACKSPACE":
            self.command_buf = self.command_buf[:-1]
            if self.search_active:
                self._sync_live_search()
            return True
        if len(key) == 1 and key.isprintable():
            self.command_buf += key
            if self.search_active:
                self._sync_live_search()
            return True
        return False

    def _handle_logs_key(self, key: str) -> bool:
        if key in ("z", "Z"):
            self.set_toast(self._toggle_search_mode())
            return True
        if key in ("f", "F"):
            idx = LOG_LEVELS.index(self.log_level) if self.log_level in LOG_LEVELS else 0
            self.log_level = LOG_LEVELS[(idx + 1) % len(LOG_LEVELS)]
            self.log_scroll_offset = 0
            self.set_toast(f"Log filter: {self.log_level}")
            return True
        if key in ("w", "W"):
            if self.log_scroll_offset > 0 and self._last_bottom_anchor_seq > 0:
                self._pending_wrap_anchor_seq = self._last_bottom_anchor_seq
            self.log_wrap = not self.log_wrap
            self.log_x_offset = 0
            self.set_toast(f"Log wrap: {'ON' if self.log_wrap else 'OFF'}")
            return True
        if key == "[":
            if not self.log_wrap and self.log_x_offset > 0:
                self.log_x_offset = max(0, self.log_x_offset - 16)
                return True
            return False
        if key == "]":
            self.log_wrap = False
            self.log_x_offset += 16
            return True
        if key in ("x", "X"):
            return self._ask_confirm(
                title="Confirm Clear Logs",
                message="Clear all buffered server log entries?",
                confirm_label="Clear logs",
                action=lambda: self.execute_command("clear"),
            )
        scroll_deltas = {
            "UP": 1,
            "k": 1,
            "DOWN": -1,
            "j": -1,
            "PGUP": 10,
            "K": 10,
            "CTRL_U": 10,
            "PGDN": -10,
            "J": -10,
            "CTRL_D": -10,
            "CTRL_B": 20,
            "CTRL_F": -20,
        }
        if key in scroll_deltas:
            self.log_scroll_offset = max(0, self.log_scroll_offset + scroll_deltas[key])
            return True
        if key in ("HOME", "g"):
            self.log_scroll_offset = 10**9
            if self.log_has_older:
                self._log_nav_request = "top"
            return True
        if key in ("END", "G"):
            self._reset_log_scroll()
            return True
        return False

    def _handle_clients_key(
        self, key: str, *, clients_count: int, selected_client: dict[str, Any] | None
    ) -> bool:
        if key in ("z", "Z"):
            self.set_toast(self._toggle_search_mode())
            return True
        if clients_count > 0:
            if key in ("UP", "k"):
                self.selected_client_idx = max(0, self.selected_client_idx - 1)
                return True
            if key in ("DOWN", "j"):
                self.selected_client_idx = min(clients_count - 1, self.selected_client_idx + 1)
                return True
            if key in ("HOME", "g"):
                self.selected_client_idx = 0
                return True
            if key in ("END", "G"):
                self.selected_client_idx = clients_count - 1
                return True
        if not selected_client or not selected_client.get("ip"):
            return False
        ip = str(selected_client["ip"])
        role = str(selected_client.get("role") or "presenter").lower()
        if role == "host":
            return False
        if key in ("m", "M"):
            cmd_name = "unmute" if selected_client.get("muted") else "mute"
            self.set_toast(self.execute_command(f"{cmd_name} {shlex.quote(ip)}"))
            return True
        if key == "K":
            safe_ip = sanitize_terminal_text(ip)
            extra = " (releases active Admin role)" if role == "admin" else ""
            return self._ask_confirm(
                title="Confirm Kick",
                message=f"Kick client {safe_ip}{extra} and drop its active connections?",
                confirm_label="Kick client",
                action=lambda: self.execute_command(f"kick {shlex.quote(ip)}"),
            )
        if key in ("x", "X"):
            if not selected_client.get("banned"):
                safe_ip = sanitize_terminal_text(ip)
                extra = " (releases active Admin role)" if role == "admin" else ""
                return self._ask_confirm(
                    title="Confirm Ban",
                    message=f"Ban client {safe_ip}{extra} and drop its active connections?",
                    confirm_label="Ban IP",
                    action=lambda: self.execute_command(f"ban {shlex.quote(ip)}"),
                )
            self.set_toast(self.execute_command(f"unban {shlex.quote(ip)}"))
            return True
        if key in ("r", "R"):
            roles = ("presenter", "moderator", "viewer")
            next_role = roles[(roles.index(role) + 1) % len(roles)] if role in roles else "presenter"
            if role == "admin":
                safe_ip = sanitize_terminal_text(ip)
                return self._ask_confirm(
                    title="Demote Active Admin",
                    message=f"Demote Admin {safe_ip} to {next_role} and release Admin claim?",
                    confirm_label="Demote",
                    action=lambda: self.execute_command(f"role {shlex.quote(ip)} {next_role}"),
                )
            self.set_toast(self.execute_command(f"role {shlex.quote(ip)} {next_role}"))
            return True
        if key in ("t", "T") and selected_client.get("mac"):
            mac = str(selected_client["mac"])
            cmd_name = "untrust" if selected_client.get("trusted") else "trust"
            self.set_toast(self.execute_command(f"{cmd_name} {shlex.quote(mac)}"))
            return True
        return False

    def _activate_session_control_item(self, item_id: str, snap: dict[str, Any]) -> bool:
        if item_id == "mode":
            modes = list(
                snap.get("available_modes")
                or ["presentation", "remote", "media", "navigation", "simple"]
            )
            cur = str(snap.get("mode") or "presentation")
            nxt = modes[(modes.index(cur) + 1) % len(modes)] if cur in modes else modes[0]
            self.set_toast(self.execute_command(f"mode {nxt}"))
            return True
        if item_id == "auto_title":
            opts = ("off", "deck", "slide", "auto")
            cur = str(snap.get("auto_title_mode") or "off").lower()
            nxt = opts[(opts.index(cur) + 1) % len(opts)] if cur in opts else "off"
            self.set_toast(self.execute_command(f"auto-title {nxt}"))
            return True
        if item_id == "room_access":
            cur_lock = bool(snap.get("lock_ip", True))
            self.set_toast(self.execute_command("multi" if cur_lock else "single"))
            return True
        if item_id == "policy":
            policies = ("allow", "viewer", "muted", "reject")
            cur = str(snap.get("join_policy") or "allow")
            nxt = policies[(policies.index(cur) + 1) % len(policies)] if cur in policies else "allow"
            self.set_toast(self.execute_command(f"policy {nxt}"))
            return True
        if item_id == "monitor":
            mons = [
                str(m.get("id"))
                for m in (snap.get("monitors") or [])
                if isinstance(m, dict) and m.get("id")
            ] or ["auto"]
            cur = str(snap.get("selected_monitor") or "auto")
            nxt = mons[(mons.index(cur) + 1) % len(mons)] if cur in mons else mons[0]
            self.set_toast(self.execute_command(f"monitor {shlex.quote(nxt)}"))
            return True
        return False

    def _activate_control_item(self, item_id: str, snap: dict[str, Any]) -> bool:
        if self._activate_session_control_item(item_id, snap):
            return True
        if item_id == "pin":
            self.set_toast(self.execute_command("pin"))
            return True
        if item_id == "rotate":
            self.set_toast(self.execute_command("rotate"))
            return True
        if item_id == "rotate_kick":
            return self._ask_confirm(
                title="Confirm Rotate & Kick",
                message="Rotate the session token immediately and disconnect existing guests?",
                confirm_label="Rotate & Kick",
                action=lambda: self.execute_command("rotate kick"),
            )
        if item_id == "one_use":
            self.set_toast(self.execute_command("qr once"))
            return True
        if item_id == "unlock":
            return self._queue_destructive_confirm("unlock", [])
        if item_id == "reset_admin":
            return self._ask_confirm(
                title="Confirm Reset Admin",
                message="Release the current Admin role claim so the next Admin scan can claim it?",
                confirm_label="Reset Admin",
                action=lambda: self.execute_command("reset-admin"),
            )
        if item_id == "stop_server":
            return self._queue_destructive_confirm("stop", [])
        if item_id == "clear_ink":
            return self._ask_confirm(
                title="Confirm Clear Paints",
                message="Clear all slide drawings and native screen overlay ink?",
                confirm_label="Clear all",
                action=lambda: self.execute_command("clear-ink"),
            )
        if item_id == "export_md":
            self.set_toast(self.execute_command("export md combined"))
            return True
        if item_id == "debug_bundle":
            self.set_toast(self.execute_command("debug-bundle"))
            return True
        if item_id == "purge":
            return self._queue_destructive_confirm("purge", [])
        setter = getattr(self.source, "set_feature", None)
        if callable(setter):
            rows = {r.item_id: r.active for r in build_control_rows(snap, include_all=True)}
            next_val = not bool(rows.get(item_id, False))
            setter(item_id, next_val)
            self.set_toast(f"{item_id.replace('_', ' ').title()}: {'ON' if next_val else 'OFF'}")
            return True
        return False

    def _handle_controls_key(self, key: str) -> bool:
        snap = self._last_snapshot or self.source.get_snapshot()
        rows = build_control_rows(snap, supports_detach=self.source.supports_detach)
        if not rows:
            return False
        if key in ("UP", "k"):
            self.selected_control_idx = max(0, self.selected_control_idx - 1)
            return True
        if key in ("DOWN", "j"):
            self.selected_control_idx = min(len(rows) - 1, self.selected_control_idx + 1)
            return True
        if key in ("HOME", "g"):
            self.selected_control_idx = 0
            return True
        if key in ("END", "G"):
            self.selected_control_idx = len(rows) - 1
            return True
        if key in ("ENTER", " "):
            clamped = max(0, min(self.selected_control_idx, len(rows) - 1))
            return self._activate_control_item(rows[clamped].item_id, snap)
        return False

    def _handle_info_key(self, key: str) -> bool:
        if key in ("r", "R"):
            self.set_toast(self._cycle_qr_mode())
            return True
        if key in ("p", "P"):
            self.set_toast(self.execute_command("pin"))
            return True
        return False

    def _handle_overlay_or_prompt_key(self, key: str) -> bool | None:
        """Handle modal overlays and command/search prompts; return None if key should fall through."""
        if self.pending_confirm is not None:
            return self._handle_confirm_key(key)
        if self.show_help_overlay:
            if key in ("UP", "k"):
                self.help_scroll_offset = max(0, self.help_scroll_offset - 1)
                return True
            if key in ("DOWN", "j"):
                self.help_scroll_offset += 1
                return True
            if key == "PGUP":
                self.help_scroll_offset = max(0, self.help_scroll_offset - 8)
                return True
            if key == "PGDN":
                self.help_scroll_offset += 8
                return True
            if key in ("HOME", "g"):
                self.help_scroll_offset = 0
                return True
            if key in ("END", "G"):
                self.help_scroll_offset = 10**6
                return True
            if key in ("ESC", "ENTER", "q", "Q", "?", "h", "H", " "):
                self.show_help_overlay = False
                self.help_scroll_offset = 0
                return True
            return False
        if self.command_active or self.search_active:
            return self._handle_input_key(key)
        if key == "?":
            self.show_help_overlay = True
            self.help_scroll_offset = 0
            return True
        if key == ":":
            self.command_active = True
            self.search_active = False
            self.command_buf = ""
            return True
        if key == "/":
            self.search_active = True
            self.command_active = False
            if self.view not in ("clients", "logs"):
                self.view = "logs"
                self._reset_log_scroll()
            self._search_prev_query = self.client_query if self.view == "clients" else self.log_query
            self.command_buf = self._search_prev_query
            return True
        return None

    def handle_key(
        self, key: str, *, clients_count: int = 0, selected_client: dict[str, Any] | None = None
    ) -> bool:
        """Process a single keystroke; return True when an immediate redraw is needed."""
        handled = self._handle_overlay_or_prompt_key(key)
        if handled is not None:
            return handled
        if key == "ESC" and self.view == "logs" and self.log_query:
            self.log_query = ""
            self.log_scroll_offset = 0
            self._log_nav_request = "live"
            self.set_toast("Cleared log search filter.")
            return True
        if key == "ESC" and self.view == "clients" and self.client_query:
            self.client_query = ""
            self.selected_client_idx = 0
            self.set_toast("Cleared client search filter.")
            return True

        if key in ("LEFT", "SHIFT_TAB", "h", "H"):
            return self._step_tab(-1)
        if key in ("RIGHT", "TAB", "l", "L"):
            return self._step_tab(1)
        if key in _TAB_HOTKEYS:
            self.view = _TAB_HOTKEYS[key]
            if self.view == "logs":
                self._reset_log_scroll()
            return True

        quick_cmds = {"o": "open", "O": "open", "a": "admin", "A": "admin", "u": "copy", "U": "copy"}
        if key in quick_cmds:
            self.set_toast(self.execute_command(quick_cmds[key]))
            return True
        if key in ("q", "Q"):
            if self.source.supports_detach:
                self._detached = True
                self._should_exit = True
                return True
            return self._ask_confirm(
                title="Confirm Quit",
                message="Stop Slider server and disconnect all clients?",
                confirm_label="Stop server",
                action=self._run_quit_action,
            )
        if key in ("d", "D") and self.source.supports_detach:
            self._detached = True
            self._should_exit = True
            return True
        if key == "S" and self.source.supports_detach:
            return self._queue_destructive_confirm("stop", [])

        if self.view == "info":
            return self._handle_info_key(key)
        if self.view == "logs":
            return self._handle_logs_key(key)
        if self.view == "clients":
            return self._handle_clients_key(
                key, clients_count=clients_count, selected_client=selected_client
            )
        if self.view == "controls":
            return self._handle_controls_key(key)
        return False

    def count_entry_rows(self, entries: list[dict[str, Any]]) -> int:
        """Count wrapped visual lines *entries* would occupy at the latest log viewport width."""
        return sum(
            len(
                format_log_entry(
                    e,
                    width=self._last_log_width,
                    mod_col_w=self._last_log_mod_w,
                    log_wrap=self.log_wrap,
                    log_x_offset=self.log_x_offset,
                )
            )
            for e in entries
        )

    def _render_logs_view(self, width: int, body_height: int, logs: list[dict[str, Any]]) -> list[str]:
        filtered = self._filter_logs(logs)
        header = build_logs_header(
            width=width,
            filtered_count=len(filtered),
            total_count=self.log_total_count,
            log_level=self.log_level,
            log_query=self.log_query,
            log_scroll_offset=self.log_scroll_offset,
            log_has_older=self.log_has_older,
            log_has_newer=self.log_has_newer,
            log_wrap=self.log_wrap,
            log_x_offset=self.log_x_offset,
            search_mode=self.search_mode,
        )
        list_rows = max(1, body_height - 1)
        self._last_log_width = width
        self._last_log_list_rows = list_rows
        if not filtered:
            self._last_log_total_rows = 0
            self._last_entry_row_counts = {}
            empty_msg = (
                f"No log entries matching level={self.log_level!r} and /{self.log_query}. Press [Esc] to clear search."
                if self.log_query
                else f"No log entries matching '{self.log_level}' yet."
            )
            return [header, f"{_DIM}{empty_msg}{_RESET}"]

        max_mod_w = max(8, min(24, width // 5))
        mod_col_w = min(
            max_mod_w, max((_display_width(str(e.get("logger") or "-")) for e in filtered), default=10)
        )
        self._last_log_mod_w = mod_col_w
        visual_lines: list[str] = []
        row_counts: dict[int, int] = {}
        line_seqs: list[int] = []
        for entry in filtered:
            lines_for_entry = format_log_entry(
                entry,
                width=width,
                mod_col_w=mod_col_w,
                log_wrap=self.log_wrap,
                log_x_offset=self.log_x_offset,
            )
            seq_key = int(entry.get("seq", entry.get("id", 0)) or 0)
            if seq_key:
                row_counts[seq_key] = len(lines_for_entry)
            visual_lines.extend(lines_for_entry)
            line_seqs.extend([seq_key] * len(lines_for_entry))

        total = len(visual_lines)
        max_offset = max(0, total - list_rows)
        if self._pending_wrap_anchor_seq > 0:
            anchor = self._pending_wrap_anchor_seq
            self._pending_wrap_anchor_seq = 0
            for idx in range(len(line_seqs) - 1, -1, -1):
                if line_seqs[idx] == anchor:
                    self.log_scroll_offset = max(0, total - (idx + 1))
                    break
        self.log_scroll_offset = min(self.log_scroll_offset, max_offset)
        self._last_log_total_rows = total
        self._last_entry_row_counts = row_counts
        end_idx = total - self.log_scroll_offset
        start_idx = max(0, end_idx - list_rows)
        self._last_bottom_anchor_seq = line_seqs[end_idx - 1] if (0 < end_idx <= len(line_seqs)) else 0
        return [header, *visual_lines[start_idx:end_idx]]

    def render_frame(
        self,
        *,
        width: int,
        height: int,
        snap: dict[str, Any],
        logs: list[dict[str, Any]],
    ) -> str:
        """Render one complete ANSI screen frame sized to *width* x *height*."""
        draw_w = min(width, max(36, width - 2))
        h = "─" if self._unicode else "-"
        clients = [c for c in snap.get("clients", []) if isinstance(c, dict)]
        online_remote = sum(1 for c in clients if c.get("online") and c.get("role") != "host")
        ws_count = int(snap.get("ws_clients", 0))
        locked_ip = str(snap.get("authorized_ip") or "")

        if self._last_locked_ip != locked_ip and locked_ip:
            self.set_toast(f"Device connected & locked: {locked_ip}", ttl_s=6.0)
        elif self._last_client_count >= 0 and online_remote > self._last_client_count:
            self.set_toast(f"Client connected ({online_remote} online)", ttl_s=4.0)
        self._last_locked_ip = locked_ip
        self._last_client_count = online_remote

        mode_name = str(snap.get("mode", "?")).upper()
        backend_name = str(snap.get("backend", "?"))
        if draw_w >= 76:
            conn_badge = (
                f"{_BG_BADGE_GREEN}{_BOLD} * {online_remote} ONLINE (WS {ws_count}) {_RESET}"
                if online_remote
                else f"{_DIM}o Waiting (0 online){_RESET}"
            )
            top_title = (
                f"{_BG_ACCENT}{_BOLD} Slider v{format_version()} {_RESET} "
                f"{_CYAN}{_BOLD}[{mode_name}]{_RESET} {_DIM}|{_RESET} {backend_name}  {conn_badge}"
            )
        else:
            short_ver = format_version().split()[0]
            conn_short = (
                f"{_BG_BADGE_GREEN}{_BOLD} {online_remote} ON {_RESET}"
                if online_remote
                else f"{_DIM}0 on{_RESET}"
            )
            top_title = (
                f"{_BG_ACCENT}{_BOLD} Slider {short_ver} {_RESET} "
                f"{_CYAN}[{mode_name[:6]}]{_RESET} {conn_short}"
            )

        remote_clients = [c for c in clients if c.get("role") != "host"]
        self._last_snapshot = snap
        log_count = snap.get("log_count", len(logs))
        if draw_w < 60:
            tab_labels = {
                "info": "1 Info",
                "logs": f"2 Log({log_count})",
                "clients": f"3 Cl({len(remote_clients)})",
                "controls": "4 Ctrl",
            }
        elif draw_w < 86:
            tab_labels = {
                "info": "1 Info",
                "logs": f"2 Logs({log_count})",
                "clients": f"3 Clients({len(remote_clients)})",
                "controls": "4 Ctrl",
            }
        else:
            tab_labels = {
                "info": "1 Info/QR",
                "logs": f"2 Logs ({log_count})" if not self.log_query else f"2 Logs ({log_count}|/)",
                "clients": f"3 Clients ({len(remote_clients)})",
                "controls": "4 Controls",
            }
        tabs_left = " ".join(
            (
                f"{_BG_ACCENT}{_BOLD} {tab_labels[spec.tab_id]} {_RESET}"
                if self.view == spec.tab_id
                else f"{_BG_TAB} {tab_labels[spec.tab_id]} {_RESET}"
            )
            for spec in _TABS
        )
        tab_cue = f"{_DIM}< h/l >{_RESET}" if draw_w >= 72 else ""
        gap = draw_w - _ansi_len(tabs_left) - _ansi_len(tab_cue)
        tabs_line = (
            tabs_left + (" " * gap) + tab_cue
            if (tab_cue and gap >= 2)
            else _clip_line(tabs_left, draw_w)
        )
        lines: list[str] = [_clip_line(top_title, draw_w), tabs_line, _DIM + (h * draw_w) + _RESET]

        now = time.monotonic()
        active_toast = (
            self.status_message if (self.status_message and now < self.status_expires_at) else ""
        )
        body_height = max(4, height - len(lines) - (3 if active_toast else 2))

        if self.view == "info":
            qr_title, active_qr_url = self._resolve_active_qr(snap)
            active_qr_mode = self._qr_modes[self._qr_mode_idx % len(self._qr_modes)]
            body_lines = render_info_view(
                self.source,
                width=draw_w,
                body_height=body_height,
                snap=snap,
                qr_lines=self._get_qr_lines(active_qr_url),
                unicode_box=self._unicode,
                qr_title=qr_title,
                qr_url=active_qr_url,
                qr_mode=active_qr_mode,
            )
        elif self.view == "logs":
            body_lines = self._render_logs_view(draw_w, body_height, logs)
        elif self.view == "controls":
            body_lines, self.selected_control_idx = render_controls_view(
                width=draw_w,
                body_height=body_height,
                snap=snap,
                selected_idx=self.selected_control_idx,
                unicode_box=self._unicode,
                supports_detach=self.source.supports_detach,
            )
        else:
            filtered_clients = self._filter_clients(clients)
            body_lines, self.selected_client_idx = render_clients_view(
                width=draw_w,
                body_height=body_height,
                clients=filtered_clients,
                selected_idx=self.selected_client_idx,
                unicode_box=self._unicode,
                client_query=self.client_query,
                search_mode=self.search_mode,
            )

        while len(body_lines) < body_height:
            body_lines.append("")
        body_lines = body_lines[:body_height]
        if self.pending_confirm is not None:
            body_lines = overlay_confirm_dialog(
                body_lines, draw_w, self.pending_confirm, unicode_box=self._unicode
            )
        elif self.show_help_overlay:
            body_lines, self.help_scroll_offset = overlay_help_dialog(
                body_lines,
                draw_w,
                unicode_box=self._unicode,
                scroll_offset=self.help_scroll_offset,
                supports_detach=self.source.supports_detach,
            )
        lines.extend(body_lines)
        lines.append(_DIM + (h * draw_w) + _RESET)
        if active_toast:
            safe_toast = sanitize_terminal_text(active_toast)
            lines.append(_clip_line(f"{_YELLOW}{_BOLD}* {safe_toast}{_RESET}", draw_w))
        lines.append(
            render_footer_prompt(
                draw_w=draw_w,
                view=self.view,
                supports_detach=self.source.supports_detach,
                pending_confirm=self.pending_confirm,
                command_active=self.command_active,
                search_active=self.search_active,
                command_buf=self.command_buf,
                log_wrap=self.log_wrap,
                log_x_offset=self.log_x_offset,
                log_level=self.log_level,
                search_mode=self.search_mode,
            )
        )
        return "\x1b[H" + "\n".join(f"{line}\x1b[K" for line in lines[:height]) + "\x1b[J"


def run_tui_loop(
    source: TuiDataSource,
    *,
    initial_view: str = "info",
    console: _ConsoleIO | None = None,
    stop_event: Any = None,
    tick_fn: Callable[[], None] | None = None,
    silence_logging: bool = True,
    refresh_interval_s: float = 0.4,
) -> bool:
    """Run the interactive TUI event loop cleanly; return True if detached rather than stopping."""
    tui = SliderTUI(source, initial_view=initial_view)
    log_window = _PagedLogWindow()
    io_ctx = console or _ConsoleIO()
    silencer_ctx = _SilencedStreamHandlers([]) if silence_logging else contextlib.nullcontext()

    with silencer_ctx, io_ctx as term:
        last_refresh = 0.0
        cached_snap: dict[str, Any] = {}
        cached_logs: list[dict[str, Any]] = []
        dirty = True
        consecutive_errors = 0

        while not tui._should_exit:
            if stop_event is not None and stop_event.is_set():
                break
            if tick_fn is not None:
                tick_fn()
            if term.consume_resize():
                dirty = True
            now = time.monotonic()
            if dirty or (now - last_refresh) >= refresh_interval_s:
                try:
                    cached_snap = source.get_snapshot()
                    if tui.view == "logs":
                        cached_logs = log_window.sync(source, tui)
                    consecutive_errors = 0
                except Exception as exc:
                    consecutive_errors += 1
                    tui.set_toast(f"Connection error: {exc}", ttl_s=3.0)
                    if source.supports_detach and consecutive_errors >= 3:
                        break
                last_refresh = now
                w, h = term.terminal_size()
                term.out.write(tui.render_frame(width=w, height=h, snap=cached_snap, logs=cached_logs))
                term.out.flush()
                dirty = False

            key = term.read_key(timeout=0.08)
            while key is not None and not tui._should_exit:
                raw_clients = [c for c in cached_snap.get("clients", []) if isinstance(c, dict)]
                clients = tui._filter_clients(raw_clients) if tui.view == "clients" else raw_clients
                sel = (
                    clients[tui.selected_client_idx]
                    if clients and 0 <= tui.selected_client_idx < len(clients)
                    else None
                )
                if tui.handle_key(key, clients_count=len(clients), selected_client=sel):
                    dirty = True
                if tui._should_exit:
                    break
                key = term.read_key(timeout=0.0)
    return tui.detached
