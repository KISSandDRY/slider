"""Pure ANSI view renderers (Info/QR, Logs, Clients, Confirmation Overlay) for Slider TUI."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ._security import sanitize_terminal_text
from .log_buffer import LOG_LEVEL_BADGES, LOG_LEVELS
from .tui_console import (
    _BG_ACCENT,
    _BG_BADGE_RED,
    _BG_BADGE_YELLOW,
    _BG_ROW_SEL,
    _BG_TAB,
    _BLUE,
    _BOLD,
    _BRIGHT_CYAN,
    _BRIGHT_GREEN,
    _CYAN,
    _DIM,
    _GREEN,
    _RED,
    _RESET,
    _YELLOW,
    _ansi_len,
    _box_card,
    _clip_line,
    _display_width,
    _pad_ansi,
    _slice_cells,
    _wrap_cells,
)
from .tui_source import TuiDataSource


@dataclass(frozen=True, slots=True)
class _TabSpec:
    tab_id: str
    title: str
    keys: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _ConfirmPrompt:
    title: str
    message: str
    confirm_label: str
    action: Callable[[], str]


_TABS: tuple[_TabSpec, ...] = (
    _TabSpec("info", "1 Info/QR", ("1", "i", "I")),
    _TabSpec("logs", "2 Logs", ("2",)),
    _TabSpec("clients", "3 Clients", ("3", "c", "C")),
)
_TAB_ORDER: tuple[str, ...] = tuple(t.tab_id for t in _TABS)
_TAB_HOTKEYS: dict[str, str] = {k: spec.tab_id for spec in _TABS for k in spec.keys}

_LEVEL_COLORS: dict[str, str] = {
    "DEBUG": _DIM,
    "INFO": _GREEN,
    "WARNING": _YELLOW,
    "ERROR": _RED,
    "CRITICAL": _RED,
}


def overlay_help_dialog(
    body_lines: list[str],
    draw_w: int,
    *,
    unicode_box: bool,
) -> list[str]:
    """Render a structured multi-line command & shortcut help box over *body_lines*."""
    help_rows = [
        f"{_BOLD}Navigation:{_RESET}  [1..3] Tabs   [h/l <-/->] Switch Tab   [j/k ↑/↓] Scroll   [g/G] Top/Live",
        f"{_BOLD}Logs Tab:{_RESET}    [w] Toggle Wrap (keeps position)   [/] Search   [f] Level   [[] / []] Pan   [x] Clear",
        f"{_BOLD}Info / QR:{_RESET}   [r] Cycle QR Role   [p] Toggle PIN   [o] Remote   [a] Admin   [u] Copy URL",
        f"{_BOLD}Commands:{_RESET}    :qr [session|presenter|moderator|viewer|once]   :pin   :rotate [kick]",
        "             :mode <presentation|remote|media|navigation|simple>   :policy <allow|viewer|muted|reject>",
        "             :mute/unmute <ip|all>   :ban/unban <ip>   :unlock   :clear-ink",
        "             :export [md|json|csv] [combined|qa|rehearsal|moderation] [path] [--raw]",
        "             :wrap | :nowrap   :filter <text>   :clear   :quit",
        "",
        f"{_BG_TAB} Press [Esc], [Enter], [q], or [?] to close help {_RESET}",
    ]
    dialog_w = min(draw_w, max(54, min(92, draw_w - 4)))
    inner_w = max(30, dialog_w - 4)
    wrapped: list[str] = []
    for row in help_rows:
        if _ansi_len(row) <= inner_w:
            wrapped.append(row)
        else:
            wrapped.append(_clip_line(row, inner_w))
    dialog_rows = _box_card(
        "Slider TUI Help & Commands",
        wrapped,
        dialog_w,
        unicode_box=unicode_box,
        border_color=_CYAN,
        title_color=_BRIGHT_CYAN,
    )
    out = list(body_lines)
    top_row = max(0, (len(out) - len(dialog_rows)) // 2)
    left_col = max(0, (draw_w - dialog_w) // 2)
    margin = " " * left_col
    for idx, dline in enumerate(dialog_rows):
        row_idx = top_row + idx
        if row_idx < len(out):
            out[row_idx] = _clip_line(margin + dline, draw_w)
    return out


def overlay_confirm_dialog(
    body_lines: list[str],
    draw_w: int,
    prompt: _ConfirmPrompt,
    *,
    unicode_box: bool,
) -> list[str]:
    """Render a crisp centered confirmation dialog box cleanly over *body_lines*."""
    dialog_w = min(
        draw_w,
        max(40, min(68, max(_display_width(prompt.title) + 10, _display_width(prompt.message) + 8))),
    )
    inner_w = max(20, dialog_w - 4)
    msg_rows = _wrap_cells(prompt.message, inner_w)
    btn_line = (
        f"{_BG_BADGE_RED}{_BOLD} [y] {prompt.confirm_label} {_RESET}   "
        f"{_BG_TAB} [n / Esc] Cancel {_RESET}"
    )
    dialog_rows = _box_card(
        prompt.title,
        [*msg_rows, "", btn_line],
        dialog_w,
        unicode_box=unicode_box,
        border_color=_YELLOW,
        title_color=_YELLOW,
    )
    out = list(body_lines)
    top_row = max(0, (len(out) - len(dialog_rows)) // 2)
    left_col = max(0, (draw_w - dialog_w) // 2)
    margin = " " * left_col
    for idx, dline in enumerate(dialog_rows):
        row_idx = top_row + idx
        if row_idx < len(out):
            out[row_idx] = _clip_line(margin + dline, draw_w)
    return out


def build_session_info_lines(
    source: TuiDataSource, snap: dict[str, Any], *, unicode_box: bool
) -> list[str]:
    remote_url = str(snap.get("invite_url") or source.remote_url)
    admin_url = f"{remote_url.rstrip('/')}/admin"
    lock_enabled = bool(snap.get("lock_ip", True))
    locked_ip = str(snap.get("authorized_ip") or "")
    if lock_enabled and locked_ip:
        lock_str = f"{_GREEN}* Locked to {locked_ip}{_RESET}"
    elif lock_enabled:
        lock_str = f"{_YELLOW}~ Waiting for 1st phone{_RESET}"
    else:
        lock_str = f"{_CYAN}+ Multi-device (--no-ip-lock){_RESET}"

    tls_fp = str(snap.get("tls_sha256") or "")
    mdns_url = str(snap.get("mdns_url") or "")
    join_policy = snap.get("join_policy", "allow")
    admin_mode = snap.get("admin_mode", "first")
    raw_sec = snap.get("security")
    sec: dict[str, Any] = raw_sec if isinstance(raw_sec, dict) else {}
    raw_pin = sec.get("pin")
    pin_info: dict[str, Any] = raw_pin if isinstance(raw_pin, dict) else {}
    raw_rot = sec.get("token_rotation")
    rot_info: dict[str, Any] = raw_rot if isinstance(raw_rot, dict) else {}
    out: list[str] = [
        f"{_BOLD}Remote URL:{_RESET}  {_BRIGHT_CYAN}{remote_url}{_RESET}",
        *([f"{_BOLD}mDNS URL:{_RESET}    {_CYAN}{mdns_url}{_RESET}"] if mdns_url else []),
        f"{_BOLD}Admin URL:{_RESET}   {_BLUE}{admin_url}{_RESET}",
        f"{_BOLD}IP Lock:{_RESET}     {lock_str}",
        f"{_BOLD}Access:{_RESET}      Join={join_policy}  |  Admin={admin_mode}",
    ]
    if pin_info.get("enabled"):
        pin_val = sanitize_terminal_text(str(pin_info.get("pin") or ""))
        out.append(f"{_BOLD}Join PIN:{_RESET}    {_YELLOW}{_BOLD}{pin_val}{_RESET} (required)")
    if rot_info.get("grace_active"):
        out.append(
            f"{_BOLD}Token Grace:{_RESET} {_YELLOW}{int(rot_info.get('grace_remaining_s', 0))}s remaining{_RESET}"
        )
    if tls_fp:
        out.append(f"{_BOLD}TLS SHA-256:{_RESET} {_DIM}{tls_fp}{_RESET}")

    qa_total = int((snap.get("qa") or {}).get("total") or 0)
    reh = snap.get("rehearsal") or {}
    reh_slides = max(int(reh.get("visited_slides") or 0), len(reh.get("slides") or []))
    mod_count = int(snap.get("moderation_count") or 0)
    if qa_total > 0 or reh_slides > 0 or mod_count > 0:
        parts: list[str] = []
        if qa_total > 0:
            parts.append(f"{qa_total} Q&A")
        if reh_slides > 0:
            parts.append(f"{reh_slides} slides")
        if mod_count > 0:
            parts.append(f"{mod_count} mod")
        out.append(
            f"{_BOLD}Reports:{_RESET}     {_GREEN}{' · '.join(parts)}{_RESET} {_DIM}(:export md|json|csv){_RESET}"
        )

    pres = snap.get("presentation")
    win = snap.get("window") or {}
    if isinstance(pres, dict):
        s_tot = pres.get("total_slides")
        s_cur = pres.get("current_slide", 1)
        slide_info = f"Slide {s_cur}/{s_tot}" if s_tot else f"Slide {s_cur}"
        win_title = sanitize_terminal_text(str(win.get("title") or pres.get("deck") or "")).strip()
        dash = "—" if unicode_box else "-"
        focus_txt = f"{slide_info} {dash} {win_title}" if win_title else slide_info
        out.append(f"{_BOLD}Deck/Focus:{_RESET}  {focus_txt}")
    return out


def render_info_view(
    source: TuiDataSource,
    *,
    width: int,
    body_height: int,
    snap: dict[str, Any],
    qr_lines: list[str],
    unicode_box: bool,
    qr_title: str = "Scan on Phone",
    qr_url: str = "",
) -> list[str]:
    remote_url = qr_url or str(snap.get("invite_url") or source.remote_url)
    info_lines = build_session_info_lines(source, snap, unicode_box=unicode_box)
    if qr_url and qr_url != str(snap.get("invite_url") or source.remote_url):
        info_lines.append(f"{_BOLD}QR Target:{_RESET}   {_GREEN}{qr_title}{_RESET}")
        info_lines.append(f"{_BOLD}QR Link:{_RESET}     {_DIM}{qr_url}{_RESET}")

    if source.no_qr:
        return _box_card(
            "Connection & Session",
            [*info_lines, "", f"{_DIM}QR display disabled (--no-qr).{_RESET}"],
            width,
            unicode_box=unicode_box,
        )

    if not qr_lines:
        return _box_card(
            "Connection & Session",
            [*info_lines, "", f"{_YELLOW}QR unavailable (URL exceeds encoder capacity).{_RESET}"],
            width,
            unicode_box=unicode_box,
        )

    qr_inner_w = max(len(line) for line in qr_lines)
    qr_card_w = qr_inner_w + 4
    min_left_w = max(56, len(remote_url) + 18)
    if width >= qr_card_w + min_left_w + 2 and body_height >= len(qr_lines) + 2:
        left_w = width - qr_card_w - 2
        left_card = _box_card("Connection & Session", info_lines, left_w, unicode_box=unicode_box)
        right_card = _box_card(
            qr_title, qr_lines, qr_card_w, unicode_box=unicode_box, title_color=_GREEN
        )
        quit_key = "d/q" if source.supports_detach else "q"
        quit_lbl = "Detach" if source.supports_detach else "Quit"
        action_rows = [
            f"{_BOLD}[<-/-> h/l]{_RESET} Switch Tabs  {_BOLD}[1..3]{_RESET} Jump Tab",
            f"{_BOLD}[r]{_RESET} Switch QR Role     {_BOLD}[p]{_RESET} Toggle PIN",
            f"{_BOLD}[o]{_RESET} Open Remote        {_BOLD}[a]{_RESET} Open Admin",
            f"{_BOLD}[u]{_RESET} Copy URL           {_BOLD}[{quit_key}]{_RESET} {quit_lbl}",
        ]
        if len(right_card) >= len(left_card) + len(action_rows) + 3:
            left_card.append("")
            left_card.extend(
                _box_card(
                    "Quick Actions", action_rows, left_w, unicode_box=unicode_box, title_color=_YELLOW
                )
            )
        rows = max(len(left_card), len(right_card))
        blank_left = " " * left_w
        return [
            f"{(_pad_ansi(left_card[r], left_w) if r < len(left_card) else blank_left)}  "
            f"{(right_card[r] if r < len(right_card) else '')}".rstrip()
            for r in range(rows)
        ]

    avail_qr_rows = max(0, body_height - (len(info_lines) + 4))
    if avail_qr_rows < len(qr_lines):
        hint = f"Terminal height too small for full QR ({len(qr_lines)} rows needed) — press [o] Open"
        card_title = (
            f"Connection & Session · {hint}"
            if len(info_lines) + 2 >= body_height
            else "Connection & Session"
        )
        out = _box_card(card_title, info_lines, width, unicode_box=unicode_box)
        if len(out) < body_height:
            out.append(_clip_line(f"{_YELLOW}{hint}{_RESET}", width))
        return out

    out = _box_card("Connection & Session", info_lines, width, unicode_box=unicode_box)
    qr_box = _box_card(
        "Scan QR Code",
        qr_lines,
        min(width, qr_card_w),
        unicode_box=unicode_box,
        title_color=_GREEN,
    )
    left_pad = " " * max(0, (width - min(width, qr_card_w)) // 2)
    out.extend(_clip_line(f"{left_pad}{qline}", width) for qline in qr_box)
    return out


def format_log_entry(
    entry: dict[str, Any],
    *,
    width: int,
    mod_col_w: int,
    log_wrap: bool,
    log_x_offset: int,
) -> list[str]:
    ts = sanitize_terminal_text(str(entry.get("ts", "")))
    lvl = sanitize_terminal_text(str(entry.get("level", "INFO")))
    mod = sanitize_terminal_text(str(entry.get("logger", "") or "-"))
    msg = sanitize_terminal_text(str(entry.get("message", "")))
    clr = _LEVEL_COLORS.get(lvl, "")
    lvl_tag = f"[{lvl[:5]:5s}]"
    mod_pad = mod + (" " * max(0, mod_col_w - _display_width(mod)))
    prefix = f"{_DIM}{ts:8s}{_RESET} {clr}{lvl_tag}{_RESET} {_CYAN}{mod_pad}{_RESET} "
    prefix_w = _ansi_len(prefix)

    if not log_wrap:
        msg_w = max(8, width - prefix_w)
        if width - prefix_w < 16:
            return [
                _clip_line(prefix.rstrip(), width),
                "  " + _slice_cells(msg, log_x_offset, max(8, width - 2)),
            ]
        return [_clip_line(prefix + _slice_cells(msg, log_x_offset, msg_w), width)]

    out_lines: list[str] = []
    msg_avail = width - prefix_w
    if msg_avail >= 24:
        wrapped = _wrap_cells(msg, msg_avail)
        cont_indent = (" " * min(17, prefix_w)) + f"{_DIM}|{_RESET} "
        cont_avail = max(12, width - _ansi_len(cont_indent))
        out_lines.append(_clip_line(prefix + wrapped[0], width))
        if len(wrapped) > 1:
            rest_text = " ".join(wrapped[1:]) if "\n" not in msg else "\n".join(wrapped[1:])
            out_lines.extend(
                _clip_line(cont_indent + cont, width) for cont in _wrap_cells(rest_text, cont_avail)
            )
    else:
        out_lines.append(_clip_line(prefix.rstrip(), width))
        out_lines.extend(_clip_line("  " + cont, width) for cont in _wrap_cells(msg, max(12, width - 2)))
    return out_lines


def build_logs_header(
    *,
    width: int,
    filtered_count: int,
    total_count: int,
    log_level: str,
    log_query: str,
    log_scroll_offset: int,
    log_has_older: bool,
    log_has_newer: bool,
    log_wrap: bool,
    log_x_offset: int,
) -> str:
    pills = [
        (
            f"{_BG_ACCENT}{_BOLD} {LOG_LEVEL_BADGES[lvl]} {_RESET}"
            if lvl == log_level
            else f"{_DIM}[{LOG_LEVEL_BADGES[lvl]}]{_RESET}"
        )
        for lvl in LOG_LEVELS
    ]
    lvl_bar = " ".join(pills)
    query_chip = f"  {_BG_BADGE_YELLOW} /{log_query} {_RESET}" if log_query else ""
    if log_scroll_offset == 0 and not log_has_newer:
        tail_badge = f"{_BRIGHT_GREEN}[LIVE]{_RESET}"
    elif log_has_newer:
        tail_badge = f"{_YELLOW}[HIST +{log_scroll_offset}]{_RESET}"
    elif log_has_older:
        tail_badge = f"{_YELLOW}[+{log_scroll_offset} ^more]{_RESET}"
    else:
        tail_badge = f"{_YELLOW}[+{log_scroll_offset}]{_RESET}"
    mode_badge = (
        f"{_DIM}WRAP{_RESET}"
        if log_wrap
        else (f"{_YELLOW}PAN+{log_x_offset}{_RESET}" if log_x_offset else f"{_DIM}1-LINE{_RESET}")
    )
    total_hint = (
        f"{filtered_count}/{total_count}" if total_count > filtered_count else f"{filtered_count}"
    )
    left_hdr = (
        f"{_BOLD}Server Logs{_RESET}  {lvl_bar}{query_chip}  {_DIM}({total_hint}){_RESET}  {mode_badge}"
    )
    hdr_gap = width - _ansi_len(left_hdr) - _ansi_len(tail_badge)
    if hdr_gap >= 2:
        return left_hdr + (" " * hdr_gap) + tail_badge
    return _clip_line(f"{left_hdr} {tail_badge}", width)


def render_clients_view(
    *,
    width: int,
    body_height: int,
    clients: list[dict[str, Any]],
    selected_idx: int,
    unicode_box: bool,
) -> tuple[list[str], int]:
    muted_n = sum(1 for c in clients if c.get("muted"))
    banned_n = sum(1 for c in clients if c.get("banned"))
    header = _clip_line(
        f"{_BOLD}Clients ({len(clients)}){_RESET}  "
        f"{_YELLOW}muted:{muted_n}{_RESET}  {_RED}banned:{banned_n}{_RESET}  "
        f"{_DIM}| j/k/Up/Down Select | m Mute | x Ban{_RESET}",
        width,
    )
    if not clients:
        return [header, f"{_DIM}No connected or observed clients yet.{_RESET}"], 0

    h_line = "─" if unicode_box else "-"
    col_hdr = _clip_line(
        f"{_DIM}  {'IP Address':15s} {'Hostname':14s} {'MAC Address':17s} "
        f"{'Link':5s} {'Role':6s} {'Flags':11s} {'Last Action'}{_RESET}",
        width,
    )
    list_rows = max(1, body_height - 3)
    clamped_sel = max(0, min(selected_idx, len(clients) - 1))
    start_idx = max(0, clamped_sel - list_rows + 1)
    end_idx = min(len(clients), start_idx + list_rows)
    out = [header, col_hdr, _DIM + (h_line * min(width, 90)) + _RESET]
    for idx in range(start_idx, end_idx):
        c = clients[idx]
        is_sel = idx == clamped_sel
        prefix = ">" if is_sel else " "
        ip = sanitize_terminal_text(str(c.get("ip", "?")))
        host = sanitize_terminal_text(str(c.get("hostname") or "-"))
        mac = sanitize_terminal_text(str(c.get("mac") or "-"))
        role = sanitize_terminal_text(str(c.get("role", "client")))
        online = bool(c.get("online"))
        tx = "WS" if c.get("ws") else ("HTTP" if online else "Left")
        flags = [
            tag
            for flag, tag in (("muted", "MUTED"), ("banned", "BANNED"), ("trusted", "TRUSTED"))
            if c.get(flag)
        ]
        flag_str = ",".join(flags) if flags else "OK"
        last_act = sanitize_terminal_text(str(c.get("last_action") or "-"))
        row = f"{prefix} {ip:15s} {host[:14]:14s} {mac:17s} {tx:5s} {role:6s} {flag_str:11s} {last_act}"
        if is_sel:
            styled = f"{_BG_ROW_SEL}{_BOLD}{row}{_RESET}"
        elif c.get("banned"):
            styled = f"{_RED}{row}{_RESET}"
        elif c.get("muted"):
            styled = f"{_YELLOW}{row}{_RESET}"
        elif online:
            styled = f"{_GREEN}{row}{_RESET}"
        else:
            styled = f"{_DIM}{row}{_RESET}"
        out.append(_clip_line(styled, width))
    return out, clamped_sel


def render_footer_prompt(
    *,
    draw_w: int,
    view: str,
    supports_detach: bool,
    pending_confirm: _ConfirmPrompt | None,
    command_active: bool,
    search_active: bool,
    command_buf: str,
    log_wrap: bool,
    log_x_offset: int,
    log_level: str,
) -> str:
    cursor = "\x1b[7m \x1b[0m"
    if pending_confirm is not None:
        return _clip_line(
            f"{_YELLOW}{_BOLD}Confirmation required:{_RESET} [y] {pending_confirm.confirm_label} | [n / Esc] Cancel",
            draw_w,
        )
    if command_active:
        left_p = f"{_BOLD}{_CYAN}:{_RESET} {command_buf}{cursor}"
        right_p = f"{_DIM}Enter Run | Esc Cancel | :help{_RESET}"
        p_gap = draw_w - _ansi_len(left_p) - _ansi_len(right_p)
        return left_p + (" " * p_gap) + right_p if p_gap >= 2 else _clip_line(left_p, draw_w)
    if search_active:
        left_p = f"{_BOLD}{_YELLOW}/{_RESET} {command_buf}{cursor}"
        right_p = f"{_DIM}Enter Filter Logs | Esc Cancel{_RESET}"
        p_gap = draw_w - _ansi_len(left_p) - _ansi_len(right_p)
        return left_p + (" " * p_gap) + right_p if p_gap >= 2 else _clip_line(left_p, draw_w)

    detach_hint = " | [d/q] Detach" if supports_detach else " | [q] Quit"
    if view == "logs":
        wrap_lbl = "Wrap:ON" if log_wrap else f"Pan:+{log_x_offset}"
        hints = (
            f"[h/l <-/->] Tabs | [j/k] Scroll | [g/G] Top/Live | [w] {wrap_lbl} | [[/]] Pan | "
            f"[f] Lvl:{log_level} | [/] Search | [x] Clear{detach_hint}"
        )
    elif view == "clients":
        hints = (
            f"[h/l <-/->] Tabs | [j/k] Select | [g/G] Top/End | [m] Mute | [x] Ban | "
            f"[:] Cmd{detach_hint}"
        )
    else:
        hints = (
            f"[h/l <-/->] Tabs | [1-3] Jump | [o] Open | [a] Admin | [u] Copy URL | "
            f"[:] Cmd | [/] Logs{detach_hint}"
        )
    return _clip_line(f"{_DIM}{hints}{_RESET}", draw_w)
