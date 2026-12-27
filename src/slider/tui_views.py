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
    _TabSpec("controls", "4 Controls", ("4", "s")),
)
_TAB_ORDER: tuple[str, ...] = tuple(t.tab_id for t in _TABS)
_TAB_HOTKEYS: dict[str, str] = {k: spec.tab_id for spec in _TABS for k in spec.keys}


def format_duration_short(raw_seconds: float | int | None) -> str:
    """Format elapsed seconds into a compact human-readable duration (e.g. '31m 40s')."""
    if raw_seconds is None:
        return "-"
    sec = max(0, round(float(raw_seconds)))
    if sec < 2:
        return "now"
    days, rem = divmod(sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins, s = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {mins:02d}m"
    if mins > 0:
        return f"{mins}m {s:02d}s"
    return f"{s}s"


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


def build_control_rows(
    snap: dict[str, Any],
    *,
    supports_detach: bool = False,
    include_all: bool = False,
) -> list[ControlRowSpec]:
    """Build mode-contextual Admin-equivalent interactive controls from *snap*."""
    mode = str(snap.get("mode") or "presentation").lower()
    auto_title = str(snap.get("auto_title_mode") or "off").lower()
    lock_ip = bool(snap.get("lock_ip", True))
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
    raw_priv = snap.get("privacy_guard")
    priv: dict[str, Any] = raw_priv if isinstance(raw_priv, dict) else {}
    priv_audio = bool(priv.get("audio_muted") or priv.get("desktop_audio_muted"))
    priv_dnd = bool(priv.get("dnd_active") or priv.get("do_not_disturb"))
    all_muted = bool(snap.get("clients_muted"))
    locked_ip = str(snap.get("authorized_ip") or "")
    admin_ip = str(snap.get("admin_ip") or "")

    rows: list[ControlRowSpec] = [
        ControlRowSpec(
            "mode", "Session", "Control Mode", mode.upper(), active=True, hint="Enter: cycle"
        ),
        ControlRowSpec(
            "auto_title",
            "Session",
            "Auto Browser Title",
            auto_title.upper(),
            active=(auto_title != "off"),
            hint="Enter: cycle",
        ),
        ControlRowSpec(
            "room_access",
            "Session",
            "Room Access",
            "SINGLE-CLIENT" if lock_ip else "MULTI-CLIENT",
            active=lock_ip,
            hint="Enter: toggle",
        ),
    ]
    if include_all or not lock_ip:
        rows.append(
            ControlRowSpec(
                "policy",
                "Session",
                "New Joiners Policy",
                policy.upper(),
                active=(policy != "reject"),
                hint="Enter: cycle",
            )
        )
    if include_all or mode in ("presentation", "remote"):
        rows.append(
            ControlRowSpec(
                "monitor",
                "Session",
                "Display Monitor",
                monitor,
                active=(monitor != "auto"),
                hint="Enter: cycle",
            )
        )

    rows.extend(
        [
            ControlRowSpec(
                "pin", "Security", "Join PIN Gate", pin_val, active=pin_on, hint="Enter: toggle"
            ),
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
            ControlRowSpec(
                "one_use", "Security", "Generate 1-Use QR Invite", "RUN", hint="Enter: create"
            ),
            ControlRowSpec(
                "mute_all",
                "Security",
                "Mute All Non-Admin Clients",
                "ON" if all_muted else "OFF",
                active=all_muted,
            ),
        ]
    )
    if include_all or locked_ip:
        rows.append(
            ControlRowSpec(
                "unlock", "Security", "Release IP Lock", locked_ip or "None", active=bool(locked_ip)
            )
        )
    if include_all or admin_ip:
        rows.append(
            ControlRowSpec(
                "reset_admin",
                "Security",
                "Reset Admin Role Claim",
                admin_ip or "Unclaimed",
                danger=bool(admin_ip),
                hint="Enter: reset",
            )
        )

    if include_all or mode == "presentation":
        rows.extend(
            [
                ControlRowSpec(
                    "qa", "Presentation", "Audience Live Q&A", "ON" if qa_on else "OFF", active=qa_on
                ),
                ControlRowSpec(
                    "qa_mod",
                    "Presentation",
                    "Q&A Moderation Queue",
                    "ON" if qa_mod else "OFF",
                    active=qa_mod,
                ),
                ControlRowSpec(
                    "reactions",
                    "Presentation",
                    "Audience Quick Reactions",
                    "ON" if reactions_on else "OFF",
                    active=reactions_on,
                ),
                ControlRowSpec(
                    "paint",
                    "Presentation",
                    "Client Slide Paint",
                    "ON" if paint_on else "OFF",
                    active=paint_on,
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
                ControlRowSpec(
                    "clear_ink", "Presentation", "Clear All Paints & Overlay", "RUN", danger=True
                ),
            ]
        )

    if include_all or mode == "remote":
        rows.extend(
            [
                ControlRowSpec(
                    "audio",
                    "Remote",
                    "Remote Host Audio Stream",
                    ("ON" if audio_on else "OFF") if audio_avail else "UNAVAILABLE",
                    active=audio_on,
                ),
                ControlRowSpec(
                    "clipboard",
                    "Remote",
                    "Admin Clipboard Sync",
                    "ON" if clipboard_on else "OFF",
                    active=clipboard_on,
                ),
            ]
        )

    rows.extend(
        [
            ControlRowSpec(
                "mdns", "Host", "mDNS (slider.local)", "ON" if mdns_on else "OFF", active=mdns_on
            ),
            ControlRowSpec(
                "privacy_audio",
                "Host",
                "Privacy: Mute Host Audio",
                "ON" if priv_audio else "OFF",
                active=priv_audio,
            ),
            ControlRowSpec(
                "privacy_dnd",
                "Host",
                "Privacy: Do Not Disturb",
                "ON" if priv_dnd else "OFF",
                active=priv_dnd,
            ),
            ControlRowSpec("export_md", "Reports", "Export Session Report (Markdown)", "RUN"),
            ControlRowSpec("debug_bundle", "Reports", "Export Sanitized Debug Bundle (ZIP)", "RUN"),
            ControlRowSpec("purge", "Reports", "Purge Session Data Now", "RUN", danger=True),
        ]
    )
    if supports_detach:
        rows.append(
            ControlRowSpec(
                "stop_server",
                "Daemon",
                "Stop Background Slider Server",
                "STOP",
                danger=True,
                hint="Enter: confirm",
            )
        )
    return rows


def render_controls_view(
    *,
    width: int,
    body_height: int,
    snap: dict[str, Any],
    selected_idx: int,
    unicode_box: bool,
    supports_detach: bool = False,
) -> tuple[list[str], int]:
    """Render the adaptive mode-contextual 4 Controls (Host Admin) tab."""
    rows = build_control_rows(snap, supports_detach=supports_detach)
    clamped = max(0, min(selected_idx, len(rows) - 1))
    mode_lbl = str(snap.get("mode") or "presentation").upper()
    if width >= 78:
        hdr_text = (
            f"{_BOLD}Host Controls ({mode_lbl}){_RESET}  "
            f"{_DIM}| j/k Select | Enter/Space Toggle/Run | :help Commands{_RESET}"
        )
    else:
        hdr_text = f"{_BOLD}Controls ({mode_lbl}){_RESET} {_DIM}[Enter] Toggle{_RESET}"
    header = _clip_line(hdr_text, width)
    h_line = "─" if unicode_box else "-"
    sep = _DIM + (h_line * min(width, max(30, width))) + _RESET
    list_rows = max(1, body_height - 2)
    start_idx = max(0, clamped - list_rows + 1)
    end_idx = min(len(rows), start_idx + list_rows)
    out = [header, sep]

    # Allocate widths adaptively so the Value column (ON/OFF/RUN) NEVER clips on narrow terminals.
    show_sec = width >= 66
    show_hint = width >= 92
    sec_w = 12 if width >= 82 else 8
    val_w = 13 if width >= 72 else 11
    fixed = 3 + (sec_w + 3 if show_sec else 0) + val_w + (16 if show_hint else 0)
    lbl_w = max(14, min(34, width - fixed))

    for idx in range(start_idx, end_idx):
        item = rows[idx]
        is_sel = idx == clamped
        prefix = ">" if is_sel else " "
        sec_part = f"[{item.section[:sec_w]:{sec_w}s}] " if show_sec else ""
        lbl_str = item.label[:lbl_w].ljust(lbl_w)
        val_str = item.value[:val_w].ljust(val_w)
        if item.danger:
            val_col = f"{_RED}{val_str}{_RESET}"
        elif item.active:
            val_col = f"{_GREEN}{val_str}{_RESET}"
        else:
            val_col = f"{_DIM}{val_str}{_RESET}"
        hint_txt = f" {_DIM}{item.hint}{_RESET}" if (show_hint and item.hint) else ""
        if is_sel:
            line = f"{_BG_ROW_SEL}{_BOLD}{prefix} {sec_part}{lbl_str} {val_str}{_RESET}{hint_txt}"
        else:
            sec_styled = f"{_CYAN}{sec_part}{_RESET}" if sec_part else ""
            line = f"{prefix} {sec_styled}{lbl_str} {val_col}{hint_txt}"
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
    scroll_offset: int = 0,
    supports_detach: bool = False,
) -> tuple[list[str], int]:
    """Render a wide, categorized, word-wrapped, scrollable Help & Commands dialog."""
    sections: list[tuple[str, list[tuple[str, str]]]] = [
        (
            "Navigation",
            [
                (
                    "[1..4] / [h/l] / [←/→]",
                    "Jump or switch between Info/QR, Logs, Clients, and Controls",
                ),
                ("[j/k] / [↑/↓] / [g/G]", "Scroll or select items; jump to top or bottom"),
                ("[/] / [z]", "Instant live search filter (Clients/Logs); toggle Exact vs Fuzzy"),
                ("[:]", "Open command bar (prefix destructive commands with ! to skip prompt)"),
                (
                    "[d/q] / [S]" if supports_detach else "[q]",
                    "Detach TUI ([d/q]) or stop background daemon ([S])"
                    if supports_detach
                    else "Stop Slider server and quit",
                ),
            ],
        ),
        (
            "Info & QR Tab",
            [
                ("[r]", "Cycle QR link (Session / Admin / Co-Presenter / Mod / Viewer / 1-Use)"),
                ("[p] / [o] / [a] / [u]", "Toggle Join PIN, open Remote, open Admin, copy URL"),
            ],
        ),
        (
            "Clients Tab (Host Authority)",
            [
                ("[m] / [K] / [x]", "Mute/Unmute, Kick, or Ban/Unban selected client (incl. Admin)"),
                ("[r] / [t]", "Cycle client role (Presenter/Moderator/Viewer); Trust/Untrust MAC"),
            ],
        ),
        (
            "Controls & Logs Tabs",
            [
                ("[4 / s] + [Enter]", "Mode-contextual Host Controls (Room Access, Security, Tools)"),
                (
                    "[w] / [[] / []] / [f] / [x]",
                    "Toggle log wrap, pan horizontally, filter level, clear logs",
                ),
            ],
        ),
        (
            "Slash / Colon Commands",
            [
                (":single / :multi", "Switch Room Access between Single-Client and Multi-Client"),
                (":mode <name>", "presentation | remote | media | navigation | simple"),
                (":auto-title <m>", "off | deck | slide | auto (automatic browser tab title)"),
                (":policy <p>", "allow | viewer | muted | reject (Multi-Client mode)"),
                (":pin / :rotate [kick]", "Toggle Join PIN; rotate URL token (optional instant kick)"),
                (
                    ":kick / :ban / :mute <ip>",
                    "Moderate any client IP (:mute all, :unban, :reset-admin)",
                ),
                (
                    ":qa / :paint / :audio / :mdns",
                    "Toggle features (:rehearsal :handoff :reactions :clipboard)",
                ),
                (":privacy <audio|dnd> [on|off]", "Mute host desktop audio or toggle Do Not Disturb"),
                (
                    ":export [md|json|csv]",
                    "Export session report; :debug-bundle; :purge; :stop; :detach",
                ),
            ],
        ),
    ]

    dialog_w = min(draw_w, max(44, min(108, draw_w - 2)))
    inner_w = max(28, dialog_w - 4)
    key_col_w = min(30, max(16, inner_w // 3))
    desc_w = max(12, inner_w - key_col_w - 2)

    all_rows: list[str] = []
    for sec_idx, (sec_title, entries) in enumerate(sections):
        if sec_idx > 0:
            all_rows.append("")
        all_rows.append(f"{_BRIGHT_CYAN}{_BOLD}{sec_title}{_RESET}")
        for key_txt, desc_txt in entries:
            if inner_w >= 58:
                wrapped_desc = _wrap_cells(desc_txt, desc_w)
                first_key = _clip_line(f"{_BOLD}{key_txt}{_RESET}", key_col_w)
                pad = " " * max(1, key_col_w - _ansi_len(first_key) + 1)
                all_rows.append(f"{first_key}{pad}{wrapped_desc[0]}")
                indent = " " * (key_col_w + 1)
                all_rows.extend(f"{indent}{cont}" for cont in wrapped_desc[1:])
            else:
                all_rows.append(_clip_line(f"{_BOLD}{key_txt}{_RESET}", inner_w))
                all_rows.extend(f"  {cont}" for cont in _wrap_cells(desc_txt, max(10, inner_w - 2)))

    max_content_rows = max(4, len(body_lines) - 4)
    max_scroll = max(0, len(all_rows) - max_content_rows)
    clamped_scroll = max(0, min(scroll_offset, max_scroll))
    visible = all_rows[clamped_scroll : clamped_scroll + max_content_rows]
    if max_scroll > 0:
        end_line = min(len(all_rows), clamped_scroll + len(visible))
        footer_bar = (
            f"{_BG_TAB} Lines {clamped_scroll + 1}-{end_line}/{len(all_rows)} "
            f"· [↑/↓ j/k] Scroll · [Esc/q/?] Close {_RESET}"
        )
    else:
        footer_bar = f"{_BG_TAB} Press [Esc], [Enter], [q], or [?] to close help {_RESET}"

    dialog_rows = _box_card(
        "Slider TUI Help & Commands",
        [*visible, "", _clip_line(footer_bar, inner_w)],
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
    return out, clamped_scroll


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
    min_left_w = max(50, min(68, len(remote_url) + 16))
    if width >= qr_card_w + min_left_w + 2 and body_height >= len(qr_lines) + 2:
        left_w = width - qr_card_w - 2
        side_info_lines = build_session_info_lines(source, snap, unicode_box=unicode_box)
        side_info_lines.append(
            f"{_BOLD}QR Roles:{_RESET}    {_format_qr_role_bar(qr_mode, max(20, left_w - 18))}"
        )
        if qr_url and qr_url != str(snap.get("invite_url") or source.remote_url):
            side_info_lines.append(f"{_BOLD}QR Target:{_RESET}   {_GREEN}{qr_title}{_RESET}")
            side_info_lines.append(f"{_BOLD}QR Link:{_RESET}     {_DIM}{qr_url}{_RESET}")
        left_card = _box_card("Connection & Session", side_info_lines, left_w, unicode_box=unicode_box)
        right_card = _box_card(
            qr_title, qr_lines, qr_card_w, unicode_box=unicode_box, title_color=_GREEN
        )
        quit_row = (
            f"{_BOLD}[d/q]{_RESET} Detach          {_BOLD}[S]{_RESET} Stop Daemon"
            if source.supports_detach
            else f"{_BOLD}[u]{_RESET} Copy URL         {_BOLD}[q]{_RESET} Quit Server"
        )
        action_rows = [
            f"{_BOLD}[4/s]{_RESET} Host Controls   {_BOLD}[r]{_RESET} Switch QR Role",
            f"{_BOLD}[p]{_RESET} Toggle PIN        {_BOLD}[o]{_RESET} Open Remote",
            f"{_BOLD}[a]{_RESET} Open Admin        {_BOLD}[u]{_RESET} Copy URL",
            quit_row,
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

    # Short terminal guard: keep the card bottom border visible by trimming overflow rows cleanly
    max_info_inner = max(2, body_height - 3)
    if len(info_lines) > max_info_inner:
        info_lines = info_lines[:max_info_inner]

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
    if width >= 90:
        hdr_extra = f"  {_DIM}| / Search | z Fuzzy | j/k Sel | m Mute | K Kick | x Ban | r Role | t Trust{_RESET}"
    elif width >= 62:
        hdr_extra = f"  {_DIM}| / Search | m Mute | K Kick | x Ban{_RESET}"
    else:
        hdr_extra = ""
    header = _clip_line(
        f"{_BOLD}Clients ({len(clients)}){_RESET}  {search_tag}{query_chip}  "
        f"{_YELLOW}muted:{muted_n}{_RESET}  {_RED}banned:{banned_n}{_RESET}{hdr_extra}",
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
    tier = "wide" if width >= 100 else ("medium" if width >= 68 else "compact")
    if tier == "wide":
        col_hdr = _clip_line(
            f"{_DIM}  {'Name / IP':22s} {'MAC Address':17s} "
            f"{'Link':5s} {'Role':9s} {'Flags':11s} {'Seen':8s} {'Last Action'}{_RESET}",
            width,
        )
    elif tier == "medium":
        col_hdr = _clip_line(
            f"{_DIM}  {'Name / IP':20s} {'Link':5s} {'Role':9s} {'Flags':11s} {'Seen':8s} {'Action'}{_RESET}",
            width,
        )
    else:
        col_hdr = _clip_line(
            f"{_DIM}  {'Name / IP':17s} {'Link':4s} {'Role':9s} {'Flags'}{_RESET}",
            width,
        )
    list_rows = max(1, body_height - 3)
    clamped_sel = max(0, min(selected_idx, len(clients) - 1))
    start_idx = max(0, clamped_sel - list_rows + 1)
    end_idx = min(len(clients), start_idx + list_rows)
    out = [header, col_hdr, _DIM + (h_line * width) + _RESET]
    for idx in range(start_idx, end_idx):
        c = clients[idx]
        is_sel = idx == clamped_sel
        prefix = ">" if is_sel else " "
        ip = sanitize_terminal_text(str(c.get("ip", "?")))
        dname = sanitize_terminal_text(str(c.get("display_name") or ""))
        ident = f"{dname} ({ip})" if (dname and dname != ip) else ip
        mac = sanitize_terminal_text(str(c.get("mac") or "N/A"))
        role = sanitize_terminal_text(str(c.get("role", "presenter")))
        online = bool(c.get("online"))
        tx = "WS" if c.get("ws") else ("HTTP" if online else "Left")
        flags: list[str] = []
        if c.get("muted"):
            rem_s = int(c.get("mute_remaining_s") or 0)
            flags.append(f"MUTED({format_duration_short(rem_s)})" if rem_s > 0 else "MUTED")
        if c.get("banned"):
            flags.append("BANNED")
        if c.get("trusted"):
            flags.append("TRUSTED")
        flag_str = ",".join(flags) if flags else "OK"
        seen_str = format_duration_short(c.get("last_seen_ago_s"))
        last_act = sanitize_terminal_text(str(c.get("last_action") or "-"))
        if tier == "wide":
            row = (
                f"{prefix} {ident[:22]:22s} {mac[:17]:17s} "
                f"{tx:5s} {role[:9]:9s} {flag_str[:11]:11s} {seen_str[:8]:8s} {last_act}"
            )
        elif tier == "medium":
            row = (
                f"{prefix} {ident[:20]:20s} {tx:5s} {role[:9]:9s} "
                f"{flag_str[:11]:11s} {seen_str[:8]:8s} {last_act}"
            )
        else:
            row = f"{prefix} {ident[:17]:17s} {tx[:4]:4s} {role[:9]:9s} {flag_str}"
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
        right_p = f"{_DIM}Live {target_lbl} [{mode_lbl}] · Enter Keep · Esc Revert{_RESET}"
        p_gap = draw_w - _ansi_len(left_p) - _ansi_len(right_p)
        return left_p + (" " * p_gap) + right_p if p_gap >= 2 else _clip_line(left_p, draw_w)

    # Right-pinned core controls so Help & Quit/Detach/Stop NEVER get clipped on narrow terminals.
    right_tail = "[?] Help | [d/q] Detach | [S] Stop" if supports_detach else "[?] Help | [q] Quit"
    mode_hint = "Fuzzy" if search_mode == "fuzzy" else "Exact"
    if view == "logs":
        wrap_lbl = "Wrap" if log_wrap else f"Pan+{log_x_offset}"
        parts = [
            f"[/] Search({mode_hint})",
            f"[f] {log_level}",
            f"[w] {wrap_lbl}",
            "[j/k] Scroll",
            "[g/G] Top/Live",
            "[z] Mode",
            "[x] Clear",
        ]
    elif view == "clients":
        parts = [
            f"[/] Search({mode_hint})",
            "[m] Mute",
            "[K] Kick",
            "[x] Ban",
            "[r] Role",
            "[t] Trust",
            "[z] Mode",
            "[:] Cmd",
        ]
    elif view == "controls":
        parts = ["[j/k] Select", "[Enter/Space] Toggle", "[:] Cmd"]
    else:
        parts = ["[r] QR Role", "[p] PIN", "[o] Remote", "[a] Admin", "[u] Copy", "[:] Cmd"]

    avail_left = draw_w - len(right_tail) - 3
    kept: list[str] = []
    used = 0
    for item in parts:
        extra = len(item) + (3 if kept else 0)
        if used + extra <= avail_left:
            kept.append(item)
            used += extra
    left_str = " | ".join(kept)
    if left_str:
        gap = max(1, draw_w - len(left_str) - len(right_tail))
        return _clip_line(f"{_DIM}{left_str}{' ' * gap}{right_tail}{_RESET}", draw_w)
    return _clip_line(f"{_DIM}{right_tail}{_RESET}", draw_w)
