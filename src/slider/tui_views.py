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
    _TabSpec("controls", "4 Controls", ("4", "s", "S")),
)
_TAB_ORDER: tuple[str, ...] = tuple(t.tab_id for t in _TABS)
_TAB_HOTKEYS: dict[str, str] = {k: spec.tab_id for spec in _TABS for k in spec.keys}


@dataclass(frozen=True, slots=True)
class ControlRowSpec:
    """Interactive control item rendered in the TUI Controls tab."""

    item_id: str
    section: str
    label: str
    value: str
    active: bool = False
    danger: bool = False
    hint: str = ""


def build_control_rows(snap: dict[str, Any]) -> list[ControlRowSpec]:
    """Build the full Admin-equivalent interactive control list from *snap*."""
    mode = str(snap.get("mode") or "presentation")
    policy = str(snap.get("join_policy") or "allow")
    monitor = str(snap.get("selected_monitor") or "auto")
    raw_sec = snap.get("security")
    sec: dict[str, Any] = raw_sec if isinstance(raw_sec, dict) else {}
    raw_pin = sec.get("pin")
    pin_info: dict[str, Any] = raw_pin if isinstance(raw_pin, dict) else {}
    pin_on = bool(pin_info.get("enabled"))
    pin_val = f"ON ({pin_info.get('pin', '')})" if pin_on else "OFF"
    rehearsal_on = bool((snap.get("rehearsal") or {}).get("enabled"))
    handoff_on = bool(snap.get("stage_handoff_enabled"))
    raw_qa = snap.get("qa")
    qa_info: dict[str, Any] = raw_qa if isinstance(raw_qa, dict) else {}
    qa_on = bool(qa_info.get("enabled"))
    qa_mod = bool(qa_info.get("moderation_required"))
    reactions_on = bool(snap.get("reactions_enabled") or (snap.get("reactions") or {}).get("enabled"))
    paint_on = bool(snap.get("client_paint_enabled"))
    raw_audio = snap.get("remote_audio")
    audio_info: dict[str, Any] = raw_audio if isinstance(raw_audio, dict) else {}
    audio_on = bool(audio_info.get("enabled"))
    audio_avail = bool(audio_info.get("available"))
    clipboard_on = bool(snap.get("clipboard_enabled"))
    raw_mdns = snap.get("mdns")
    mdns_info: dict[str, Any] = raw_mdns if isinstance(raw_mdns, dict) else {}
    mdns_on = bool(mdns_info.get("active") or snap.get("mdns_active"))
    mod_del = bool(snap.get("moderator_can_moderate_clients", True))
    raw_priv = snap.get("privacy_guard")
    priv: dict[str, Any] = raw_priv if isinstance(raw_priv, dict) else {}
    priv_audio = bool(priv.get("audio_muted") or priv.get("desktop_audio_muted"))
    priv_dnd = bool(priv.get("dnd_active") or priv.get("do_not_disturb"))
    all_muted = bool(snap.get("clients_muted"))
    locked_ip = str(snap.get("authorized_ip") or "")

    return [
        ControlRowSpec(
            "mode", "Session", "Control Mode", mode.upper(), active=True, hint="Enter: cycle"
        ),
        ControlRowSpec(
            "policy",
            "Session",
            "New Joiners Policy",
            policy.upper(),
            active=(policy != "reject"),
            hint="Enter: cycle",
        ),
        ControlRowSpec(
            "monitor",
            "Session",
            "Display Monitor",
            monitor,
            active=(monitor != "auto"),
            hint="Enter: cycle",
        ),
        ControlRowSpec("pin", "Security", "Join PIN Gate", pin_val, active=pin_on, hint="Enter: toggle"),
        ControlRowSpec(
            "rotate", "Security", "Rotate Session Token (60s grace)", "RUN", hint="Enter: rotate"
        ),
        ControlRowSpec(
            "rotate_kick",
            "Security",
            "Rotate Token & Kick Guests",
            "RUN",
            danger=True,
            hint="Enter: confirm",
        ),
        ControlRowSpec("one_use", "Security", "Generate 1-Use QR Invite", "RUN", hint="Enter: create"),
        ControlRowSpec(
            "mute_all",
            "Security",
            "Mute All Non-Admin Clients",
            "ON" if all_muted else "OFF",
            active=all_muted,
        ),
        ControlRowSpec(
            "unlock", "Security", "Release IP Lock", locked_ip or "None", active=bool(locked_ip)
        ),
        ControlRowSpec(
            "qa", "Presentation", "Audience Live Q&A", "ON" if qa_on else "OFF", active=qa_on
        ),
        ControlRowSpec(
            "qa_mod", "Presentation", "Q&A Moderation Queue", "ON" if qa_mod else "OFF", active=qa_mod
        ),
        ControlRowSpec(
            "reactions",
            "Presentation",
            "Audience Quick Reactions",
            "ON" if reactions_on else "OFF",
            active=reactions_on,
        ),
        ControlRowSpec(
            "paint", "Presentation", "Client Slide Paint", "ON" if paint_on else "OFF", active=paint_on
        ),
        ControlRowSpec(
            "handoff",
            "Presentation",
            "Stage Handoff Queue",
            "ON" if handoff_on else "OFF",
            active=handoff_on,
        ),
        ControlRowSpec(
            "rehearsal",
            "Presentation",
            "Rehearsal Pacing Timer",
            "ON" if rehearsal_on else "OFF",
            active=rehearsal_on,
        ),
        ControlRowSpec("clear_ink", "Presentation", "Clear All Paints & Overlay", "RUN", danger=True),
        ControlRowSpec(
            "audio",
            "Remote & Host",
            "Remote Host Audio Stream",
            ("ON" if audio_on else "OFF") if audio_avail else "UNAVAILABLE",
            active=audio_on,
        ),
        ControlRowSpec(
            "clipboard",
            "Remote & Host",
            "Admin Clipboard Sync",
            "ON" if clipboard_on else "OFF",
            active=clipboard_on,
        ),
        ControlRowSpec(
            "mdns", "Remote & Host", "mDNS (slider.local)", "ON" if mdns_on else "OFF", active=mdns_on
        ),
        ControlRowSpec(
            "mod_delegate",
            "Remote & Host",
            "Moderator Client Actions",
            "ON" if mod_del else "OFF",
            active=mod_del,
        ),
        ControlRowSpec(
            "privacy_audio",
            "Remote & Host",
            "Privacy: Mute Host Audio",
            "ON" if priv_audio else "OFF",
            active=priv_audio,
        ),
        ControlRowSpec(
            "privacy_dnd",
            "Remote & Host",
            "Privacy: Do Not Disturb",
            "ON" if priv_dnd else "OFF",
            active=priv_dnd,
        ),
        ControlRowSpec("export_md", "Reports & Maintenance", "Export Session Report (Markdown)", "RUN"),
        ControlRowSpec(
            "debug_bundle", "Reports & Maintenance", "Export Sanitized Debug Bundle (ZIP)", "RUN"
        ),
        ControlRowSpec("purge", "Reports & Maintenance", "Purge Session Data Now", "RUN", danger=True),
    ]


def render_controls_view(
    *,
    width: int,
    body_height: int,
    snap: dict[str, Any],
    selected_idx: int,
    unicode_box: bool,
) -> tuple[list[str], int]:
    """Render the interactive 4 Controls (Host Admin) tab."""
    rows = build_control_rows(snap)
    clamped = max(0, min(selected_idx, len(rows) - 1))
    header = _clip_line(
        f"{_BOLD}Host Controls (Admin Parity){_RESET}  "
        f"{_DIM}| j/k/Up/Down Select | Enter/Space Toggle/Run | :help Commands{_RESET}",
        width,
    )
    h_line = "─" if unicode_box else "-"
    sep = _DIM + (h_line * min(width, 96)) + _RESET
    list_rows = max(1, body_height - 2)
    start_idx = max(0, clamped - list_rows + 1)
    end_idx = min(len(rows), start_idx + list_rows)
    out = [header, sep]
    for idx in range(start_idx, end_idx):
        item = rows[idx]
        is_sel = idx == clamped
        prefix = ">" if is_sel else " "
        sec_tag = f"[{item.section[:12]:12s}]"
        if item.danger:
            val_col = f"{_RED}{item.value}{_RESET}"
        elif item.active:
            val_col = f"{_GREEN}{item.value}{_RESET}"
        else:
            val_col = f"{_DIM}{item.value}{_RESET}"
        hint_txt = f"  {_DIM}{item.hint}{_RESET}" if item.hint else ""
        if is_sel:
            line = f"{_BG_ROW_SEL}{_BOLD}{prefix} {sec_tag} {item.label:34s} {item.value:14s}{_RESET}{hint_txt}"
        else:
            line = f"{prefix} {_CYAN}{sec_tag}{_RESET} {item.label:34s} {val_col}{hint_txt}"
        out.append(_clip_line(line, width))
    return out, clamped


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
        f"{_BOLD}Navigation:{_RESET}  [1..4] Tabs   [h/l <-/->] Switch Tab   [j/k ↑/↓] Scroll/Select   [g/G] Top/End",
        f"{_BOLD}Logs Tab:{_RESET}    [w] Toggle Wrap (keeps position)   [/] Search   [f] Level   [[] / []] Pan   [x] Clear",
        f"{_BOLD}Clients Tab:{_RESET} [m] Mute/Unmute   [x] Ban/Unban   [r] Cycle Role   [t] Trust/Untrust MAC",
        f"{_BOLD}Controls:{_RESET}    [4 / s] Full Host Admin Panel — [Enter/Space] Toggle or Run any setting",
        f"{_BOLD}Info / QR:{_RESET}   [r] Cycle QR Role   [p] Toggle PIN   [o] Remote   [a] Admin   [u] Copy URL",
        f"{_BOLD}Commands:{_RESET}    :qr [session|admin|presenter|moderator|viewer|once]   :pin   :rotate [kick]",
        "             :mode <presentation|remote|media|navigation|simple>   :policy <allow|viewer|muted|reject>",
        "             :qa|:qa-mod|:reactions|:paint|:handoff|:rehearsal|:audio|:clipboard|:mdns [on|off]",
        "             :privacy <audio|dnd> [on|off]   :monitor <id>   :role <ip> <role>   :trust/:untrust <mac>",
        "             :mute/unmute <ip|all>   :ban/unban <ip>   :unlock   :clear-ink   :purge   :debug-bundle",
        "             :export [md|json|csv] [combined|qa|rehearsal|moderation] [path] [--raw]   :quit",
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


_QR_ROLE_TABS: tuple[tuple[str, str], ...] = (
    ("session", "Session"),
    ("admin", "Admin"),
    ("presenter", "Co-Pres"),
    ("moderator", "Mod"),
    ("viewer", "Viewer"),
    ("one_use", "1-Use"),
)


def _format_qr_role_bar(qr_mode: str, max_width: int) -> str:
    pills = [
        (f"{_BG_ACCENT}{_BOLD} {label} {_RESET}" if key == qr_mode else f"{_DIM}[{label}]{_RESET}")
        for key, label in _QR_ROLE_TABS
    ]
    bar = " ".join(pills) + f"  {_DIM}[r] Cycle{_RESET}"
    return _clip_line(bar, max_width)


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
    qr_mode: str = "session",
) -> list[str]:
    remote_url = qr_url or str(snap.get("invite_url") or source.remote_url)
    info_lines = build_session_info_lines(source, snap, unicode_box=unicode_box)
    info_lines.append(f"{_BOLD}QR Roles:{_RESET}    {_format_qr_role_bar(qr_mode, max(24, width - 18))}")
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
            f"{_BOLD}[<-/-> h/l]{_RESET} Switch Tabs  {_BOLD}[1..4]{_RESET} Jump Tab",
            f"{_BOLD}[4/s]{_RESET} Host Controls    {_BOLD}[r]{_RESET} Switch QR Role",
            f"{_BOLD}[p]{_RESET} Toggle PIN         {_BOLD}[o]{_RESET} Open Remote",
            f"{_BOLD}[a]{_RESET} Open Admin         {_BOLD}[u]{_RESET} Copy URL  {_BOLD}[{quit_key}]{_RESET} {quit_lbl}",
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
        qr_title,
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
    search_mode: str = "regular",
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
    search_tag = f"{_CYAN}[FUZZY]{_RESET}" if search_mode == "fuzzy" else f"{_DIM}[EXACT]{_RESET}"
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
        f"{_BOLD}Server Logs{_RESET}  {lvl_bar}  {search_tag}{query_chip}  "
        f"{_DIM}({total_hint}){_RESET}  {mode_badge}"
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
    client_query: str = "",
    search_mode: str = "regular",
) -> tuple[list[str], int]:
    muted_n = sum(1 for c in clients if c.get("muted"))
    banned_n = sum(1 for c in clients if c.get("banned"))
    search_tag = f"{_CYAN}[FUZZY]{_RESET}" if search_mode == "fuzzy" else f"{_DIM}[EXACT]{_RESET}"
    query_chip = f"  {_BG_BADGE_YELLOW} /{client_query} {_RESET}" if client_query else ""
    header = _clip_line(
        f"{_BOLD}Clients ({len(clients)}){_RESET}  {search_tag}{query_chip}  "
        f"{_YELLOW}muted:{muted_n}{_RESET}  {_RED}banned:{banned_n}{_RESET}  "
        f"{_DIM}| / Search | z Fuzzy | j/k Select | m Mute | x Ban | r Role | t Trust{_RESET}",
        width,
    )
    if not clients:
        empty_msg = (
            f"No clients matching /{client_query} ({search_mode}). Press [Esc] to clear search."
            if client_query
            else "No connected or observed clients yet."
        )
        return [header, f"{_DIM}{empty_msg}{_RESET}"], 0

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
    search_mode: str = "regular",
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
        target_lbl = "Clients" if view == "clients" else "Logs"
        mode_lbl = "FUZZY" if search_mode == "fuzzy" else "EXACT"
        left_p = f"{_BOLD}{_YELLOW}/{_RESET} {command_buf}{cursor}"
        right_p = f"{_DIM}Enter Filter {target_lbl} [{mode_lbl}] | Esc Cancel{_RESET}"
        p_gap = draw_w - _ansi_len(left_p) - _ansi_len(right_p)
        return left_p + (" " * p_gap) + right_p if p_gap >= 2 else _clip_line(left_p, draw_w)

    detach_hint = " | [d/q] Detach" if supports_detach else " | [q] Quit"
    mode_hint = "Fuzzy" if search_mode == "fuzzy" else "Exact"
    if view == "logs":
        wrap_lbl = "Wrap:ON" if log_wrap else f"Pan:+{log_x_offset}"
        hints = (
            f"[h/l <-/->] Tabs | [j/k] Scroll | [g/G] Top/Live | [w] {wrap_lbl} | [[/]] Pan | "
            f"[f] Lvl:{log_level} | [/] Search | [z] {mode_hint} | [x] Clear{detach_hint}"
        )
    elif view == "clients":
        hints = (
            f"[h/l <-/->] Tabs | [/] Search | [z] {mode_hint} | [j/k] Select | "
            f"[m] Mute | [x] Ban | [r] Role | [t] Trust | [:] Cmd{detach_hint}"
        )
    elif view == "controls":
        hints = (
            f"[h/l <-/->] Tabs | [j/k] Select | [Enter/Space] Toggle/Run | [?] Help | "
            f"[:] Cmd{detach_hint}"
        )
    else:
        hints = (
            f"[h/l <-/->] Tabs | [1-4] Jump | [r] QR Role | [o] Open | [a] Admin | "
            f"[u] Copy URL | [:] Cmd | [?] Help{detach_hint}"
        )
    return _clip_line(f"{_DIM}{hints}{_RESET}", draw_w)
