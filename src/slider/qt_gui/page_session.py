"""Home Page — Large QR Hub with vertical role bar, Quick Session Setup & Join PIN modal."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
import webbrowser

from PySide6 import QtCore, QtWidgets

from ..cli_doctor import create_debug_bundle
from ..config import MODES, VALID_JOIN_POLICIES
from ..retention import purge_all_local_traces
from .animations import MotionConfig, animate_qr_reveal, pulse_card_feedback
from .bridge import (
    CockpitBackend,
    InProcessBackend,
    as_dict,
    build_sanitized_debug_summary,
)
from .dialogs import JoinPinDialog
from .icons import get_icon, qt_text, render_qr_matrix_to_pixmap
from .theme import ThemeTokens
from .widgets import (
    AnimatedCheckBox,
    CardFrame,
    ElidedLabel,
    MetricTile,
    PillBadge,
    SegmentedControl,
    StyledComboBox,
    TogglePillButton,
    confirm_danger,
)

QR_ROLES: tuple[tuple[str, str], ...] = (
    ("remote", "Remote"),
    ("admin", "Admin"),
    ("co_presenter", "Co-Pres"),
    ("moderator", "Mod"),
    ("viewer", "Viewer"),
    ("one_use", "1-Use"),
)

MODE_SEGMENTS: tuple[tuple[str, str], ...] = (
    ("presentation", "Presentation"),
    ("remote", "Remote"),
    ("media", "Media"),
    ("navigation", "Nav"),
    ("simple", "Simple"),
)

ROOM_ACCESS_SEGMENTS: tuple[tuple[str, str], ...] = (
    ("single", "Single-Client"),
    ("multi", "Multi-Client"),
)

POLICY_SEGMENTS: tuple[tuple[str, str], ...] = (
    ("allow", "Allow"),
    ("viewer", "Viewer"),
    ("muted", "Mute"),
    ("reject", "Reject"),
)


def _format_stage_tile(
    mode: str,
    snapshot: dict[str, Any],
    *,
    is_standby: bool,
    selected_monitor: str,
) -> tuple[str, str]:
    """Build unique Active Stage headline + subtitle (no duplication with Header or Status Bar)."""
    if is_standby:
        return "Standby", "LAN listener paused"
    pres = as_dict(snapshot.get("presentation"))
    deck_title = str(pres.get("title") or pres.get("deck_name") or "").strip()
    phase = str(pres.get("presentation_phase") or pres.get("phase") or "idle")
    slide_cur = pres.get("current_slide")
    slide_tot = pres.get("total_slides")

    if mode == "presentation":
        phase_lbl = (
            "Presenting" if phase == "presenting" else ("Editor" if phase == "deck_open" else "Idle")
        )
        if isinstance(slide_cur, int) and isinstance(slide_tot, int) and slide_tot > 0:
            headline = (
                deck_title[:22] + ("…" if len(deck_title) > 22 else "")
                if deck_title
                else "Slides Active"
            )
            return headline, f"Slide {slide_cur} / {slide_tot} · {phase_lbl}"
        if deck_title:
            return deck_title[:22] + ("…" if len(deck_title) > 22 else ""), f"Deck loaded · {phase_lbl}"
        return "Slides Ready", "No active slideshow"
    if mode == "remote":
        mon_lbl = "Auto" if selected_monitor == "auto" else selected_monitor.title()
        return "Desktop Ready", f"Monitor: {mon_lbl}"
    if mode == "media":
        return "Media Ready", "Playback controls armed"
    return "Stage Ready", "Direct input armed"


def _format_latency_tile(snapshot: dict[str, Any], *, is_standby: bool) -> tuple[str, str]:
    """Build unique LAN Latency & Stream KPI values from live telemetry."""
    if is_standby:
        return "--", "Server paused"
    tel = as_dict(snapshot.get("telemetry"))
    rtt = as_dict(tel.get("rtt_ms"))
    enc = as_dict(tel.get("encode_ms"))
    p50 = rtt.get("p50")
    p95 = rtt.get("p95")
    fps = enc.get("fps")
    drops = int(tel.get("backpressure_events") or 0)
    if isinstance(p50, (int, float)) and p50 > 0:
        parts: list[str] = []
        if isinstance(p95, (int, float)) and p95 > 0:
            parts.append(f"p95 {round(p95)}ms")
        if isinstance(fps, (int, float)) and fps > 0:
            parts.append(f"{fps:.1f} FPS")
        elif drops > 0:
            parts.append(f"{drops} drops")
        else:
            parts.append("0 drops")
        return f"{round(p50)} ms", " · ".join(parts)
    if isinstance(fps, (int, float)) and fps > 0:
        return f"{fps:.1f} FPS", f"Stream active · {drops} drops"
    return "Idle", "WebSocket ready · 0 drops"


def _format_audience_tile(snapshot: dict[str, Any], *, is_standby: bool) -> tuple[str, str]:
    """Build unique Audience, Rehearsal & Overlay activity KPI values."""
    if is_standby:
        return "Paused", "Features idle in Standby"
    qa = as_dict(snapshot.get("qa"))
    reh = as_dict(snapshot.get("rehearsal"))
    ov = as_dict(snapshot.get("overlay"))
    qa_on = bool(qa.get("enabled"))
    qa_open = int(qa.get("open_count") or 0)
    reh_on = bool(reh.get("enabled"))
    reh_elapsed = int(float(reh.get("elapsed_s") or reh.get("elapsed_seconds") or 0.0))
    ov_avail = bool(ov.get("available", True)) and not bool(ov.get("failed"))
    ov_enabled = bool(ov.get("enabled", True))
    paint_on = bool(snapshot.get("client_paint_enabled"))

    if reh_on:
        mins, secs = divmod(reh_elapsed, 60)
        headline = f"Reh {mins:02d}:{secs:02d}"
    elif qa_on:
        headline = f"Q&A: {qa_open} open"
    elif ov_enabled and ov_avail:
        headline = "Overlay Ready"
    elif ov_enabled:
        headline = "Browser Ink"
    else:
        headline = "Overlay Off"

    sub_parts = [
        f"Q&A {qa_open}" if qa_on else "Q&A Off",
        "Reh On" if reh_on else "Reh Off",
        "Paint On" if paint_on else "Paint Off",
    ]
    return headline, " · ".join(sub_parts)


class SessionHomePage(QtWidgets.QWidget):
    """Landing cockpit view: large QR hub with vertical role selector & Quick Session Setup."""

    def __init__(
        self,
        backend_getter: Callable[[], CockpitBackend],
        motion: MotionConfig,
        tokens: ThemeTokens,
        task_runner: Any,
        notify: Callable[[str, str], None],
        on_state_mutated: Callable[[], None],
        on_open_updater: Callable[[], None],
        on_attach_daemon: Callable[[], None],
        parent: QtWidgets.QWidget | None = None,
        *,
        on_open_settings: Callable[[], None] | None = None,
        on_toggle_standby: Callable[[], None] | None = None,
        on_inspect_tls: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_backend = backend_getter
        self._motion = motion
        self._tokens = tokens
        self._runner = task_runner
        self._notify = notify
        self._on_mutated = on_state_mutated
        self._on_open_updater = on_open_updater
        self._on_attach_daemon = on_attach_daemon
        self._on_open_settings = on_open_settings
        self._on_toggle_standby = on_toggle_standby
        self._on_inspect_tls = on_inspect_tls
        self._urls: dict[str, Any] = {}
        self._one_use_url = ""
        self._last_qr_url = ""
        self._qr_px = 256
        self._layout_mode = "wide"
        self._syncing = False
        self._lock_ip_active = True
        self._pin_enabled = False
        self._current_pin = ""
        self._build_ui()

    def _build_ui(self) -> None:
        scroll = QtWidgets.QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        body = QtWidgets.QWidget()
        scroll.setWidget(body)
        root = QtWidgets.QVBoxLayout(body)
        root.setContentsMargins(16, 14, 16, 16)
        root.setSpacing(14)

        # Responsive metric grid (1x4 on wide/tiled, 2x2 on compact) — zero duplication with Header/StatusBar
        self._metrics_grid = QtWidgets.QGridLayout()
        self._metrics_grid.setSpacing(10)
        self.tile_clients = MetricTile("Connected Devices", "0 online")
        self.tile_stage = MetricTile("Active Stage", "Slides Ready")
        self.tile_latency = MetricTile("LAN Latency", "Idle")
        self.tile_audience = MetricTile("Audience & Overlay", "Overlay Ready")
        self._tiles = (
            self.tile_clients,
            self.tile_stage,
            self.tile_latency,
            self.tile_audience,
        )
        for i, tile in enumerate(self._tiles):
            self._metrics_grid.addWidget(tile, 0, i)
        root.addLayout(self._metrics_grid)

        # Responsive main split (side-by-side on wide/tiled, stacked on compact)
        self._main_grid = QtWidgets.QGridLayout()
        self._main_grid.setSpacing(14)
        self._qr_widget = self._build_qr_card()
        self._setup_widget = self._build_setup_card()

        self._main_grid.addWidget(self._qr_widget, 0, 0)
        self._main_grid.addWidget(self._setup_widget, 0, 1)
        self._main_grid.setColumnStretch(0, 11)
        self._main_grid.setColumnStretch(1, 10)
        root.addLayout(self._main_grid)
        root.addStretch(1)

    def set_layout_mode(self, mode: str) -> None:
        if mode == self._layout_mode:
            return
        self._layout_mode = mode
        for tile in self._tiles:
            self._metrics_grid.removeWidget(tile)
        if mode == "compact":
            for idx, tile in enumerate(self._tiles):
                self._metrics_grid.addWidget(tile, idx // 2, idx % 2)
        else:
            for idx, tile in enumerate(self._tiles):
                self._metrics_grid.addWidget(tile, 0, idx)

        self._main_grid.removeWidget(self._qr_widget)
        self._main_grid.removeWidget(self._setup_widget)
        if mode == "compact":
            self._main_grid.addWidget(self._qr_widget, 0, 0)
            self._main_grid.addWidget(self._setup_widget, 1, 0)
            self._main_grid.setColumnStretch(0, 1)
            self._main_grid.setColumnStretch(1, 0)
            self._reflow_action_grid(compact=True)
            self._set_qr_size(216)
        elif mode == "tiled":
            self._main_grid.addWidget(self._qr_widget, 0, 0)
            self._main_grid.addWidget(self._setup_widget, 0, 1)
            self._main_grid.setColumnStretch(0, 10)
            self._main_grid.setColumnStretch(1, 11)
            self._reflow_action_grid(compact=True)
            self._set_qr_size(236)
        else:
            self._main_grid.addWidget(self._qr_widget, 0, 0)
            self._main_grid.addWidget(self._setup_widget, 0, 1)
            self._main_grid.setColumnStretch(0, 10)
            self._main_grid.setColumnStretch(1, 11)
            self._reflow_action_grid(compact=False)
            self._set_qr_size(256)

    def _build_qr_card(self) -> QtWidgets.QWidget:
        self.qr_card = CardFrame(
            "Scan to Connect",
            "Pick a role to generate an instant QR link for your phone or tablet.",
        )

        # Compact horizontal role bar centered above the QR (wraps cleanly on narrow tiles)
        self.role_seg = SegmentedControl(
            QR_ROLES,
            self._motion,
            self._tokens,
            self.qr_card,
            orientation="horizontal",
        )
        self.role_seg.selectionChanged.connect(self._on_role_selected)
        self.qr_card.body_layout.addWidget(self.role_seg)

        self._qr_holder = QtWidgets.QFrame(self.qr_card)
        self._qr_holder.setObjectName("QrCard")
        qh_lay = QtWidgets.QVBoxLayout(self._qr_holder)
        qh_lay.setContentsMargins(14, 14, 14, 14)
        qh_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.qr_image = QtWidgets.QLabel("Generating QR…", self._qr_holder)
        self.qr_image.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.qr_image.setFixedSize(self._qr_px, self._qr_px)
        self.qr_image.setStyleSheet("color: #0f172a; background: #ffffff;")
        qh_lay.addWidget(self.qr_image)

        qr_center = QtWidgets.QHBoxLayout()
        qr_center.addStretch(1)
        qr_center.addWidget(self._qr_holder)
        qr_center.addStretch(1)
        self.qr_card.body_layout.addLayout(qr_center)

        self.qr_role_hint = QtWidgets.QLabel("Primary phone/tablet remote control URL", self.qr_card)
        self.qr_role_hint.setObjectName("MutedLabel")
        self.qr_role_hint.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.qr_card.body_layout.addWidget(self.qr_role_hint)

        # Aligned URL / mDNS / TLS block directly below QR
        info_box = QtWidgets.QFrame(self.qr_card)
        info_box.setObjectName("SubCard")
        info_lay = QtWidgets.QVBoxLayout(info_box)
        info_lay.setContentsMargins(12, 10, 12, 10)
        info_lay.setSpacing(8)

        url_row = QtWidgets.QHBoxLayout()
        url_row.setSpacing(6)
        self.url_label = ElidedLabel("http://127.0.0.1:41458/…", parent=info_box)
        self.url_label.setObjectName("MonoLabel")
        self.copy_url_btn = QtWidgets.QPushButton("Copy", info_box)
        self.copy_url_btn.setObjectName("ChipBtn")
        self.copy_url_btn.setFixedHeight(32)
        self.copy_url_btn.setIcon(get_icon("copy", color=self._tokens.text))
        self.copy_url_btn.clicked.connect(self._copy_active_url)
        self.open_url_btn = QtWidgets.QPushButton("Open", info_box)
        self.open_url_btn.setObjectName("ChipBtn")
        self.open_url_btn.setFixedHeight(32)
        self.open_url_btn.setIcon(get_icon("open", color=self._tokens.text))
        self.open_url_btn.clicked.connect(self._open_active_url)
        self.mint_btn = QtWidgets.QPushButton("New 1-Use", info_box)
        self.mint_btn.setObjectName("ChipBtn")
        self.mint_btn.setFixedHeight(32)
        self.mint_btn.setVisible(False)
        self.mint_btn.clicked.connect(self._mint_one_use)
        for w in (self.url_label, self.copy_url_btn, self.open_url_btn, self.mint_btn):
            url_row.addWidget(w, 1 if w is self.url_label else 0)
        info_lay.addLayout(url_row)

        mdns_row = QtWidgets.QHBoxLayout()
        mdns_row.setSpacing(6)
        self.mdns_label = ElidedLabel("mDNS: inactive", parent=info_box)
        self.mdns_label.setObjectName("MutedLabel")
        self.copy_mdns_btn = QtWidgets.QPushButton("Copy .local", info_box)
        self.copy_mdns_btn.setObjectName("ChipBtn")
        self.copy_mdns_btn.setFixedHeight(32)
        self.copy_mdns_btn.setIcon(get_icon("copy", color=self._tokens.text))
        self.copy_mdns_btn.clicked.connect(self._copy_mdns_url)
        mdns_row.addWidget(self.mdns_label, 1)
        mdns_row.addWidget(self.copy_mdns_btn)
        info_lay.addLayout(mdns_row)

        tls_row = QtWidgets.QHBoxLayout()
        tls_row.setSpacing(8)
        self.tls_badge = PillBadge("HTTP", self._tokens, tone="warn", parent=info_box)
        self.tls_fp_label = ElidedLabel("Unencrypted LAN session", parent=info_box)
        self.tls_fp_label.setObjectName("MutedLabel")
        self.enable_tls_btn = QtWidgets.QPushButton("Enable TLS", info_box)
        self.enable_tls_btn.setObjectName("ChipBtn")
        self.enable_tls_btn.setFixedHeight(32)
        self.enable_tls_btn.setIcon(get_icon("shield", color=self._tokens.accent_text))
        self.enable_tls_btn.clicked.connect(lambda: self._on_quick_tls_toggled(True))
        self.inspect_tls_btn = QtWidgets.QPushButton("Inspect Cert", info_box)
        self.inspect_tls_btn.setObjectName("ChipBtn")
        self.inspect_tls_btn.setFixedHeight(32)
        self.inspect_tls_btn.setIcon(get_icon("lock", color=self._tokens.ok))
        self.inspect_tls_btn.setVisible(False)
        self.inspect_tls_btn.clicked.connect(
            lambda _c=False: self._on_inspect_tls() if self._on_inspect_tls else None
        )
        self.copy_tls_btn = QtWidgets.QPushButton("Copy SHA-256", info_box)
        self.copy_tls_btn.setObjectName("ChipBtn")
        self.copy_tls_btn.setFixedHeight(32)
        self.copy_tls_btn.setVisible(False)
        self.copy_tls_btn.clicked.connect(self._copy_tls_fp)
        tls_row.addWidget(self.tls_badge, 0)
        tls_row.addWidget(self.tls_fp_label, 1)
        tls_row.addWidget(self.enable_tls_btn, 0)
        tls_row.addWidget(self.inspect_tls_btn, 0)
        tls_row.addWidget(self.copy_tls_btn, 0)
        info_lay.addLayout(tls_row)

        self.qr_card.body_layout.addWidget(info_box)
        self.qr_card.body_layout.addStretch(1)
        return self.qr_card

    def _reflow_action_grid(self, *, compact: bool) -> None:
        for btn in self._sec_buttons:
            self._sec_grid.removeWidget(btn)
        if compact:
            for i, btn in enumerate(self._sec_buttons):
                self._sec_grid.addWidget(btn, i // 2, i % 2)
        else:
            for i, btn in enumerate(self._sec_buttons):
                self._sec_grid.addWidget(btn, 0, i)

    def _set_qr_size(self, px: int) -> None:
        if px == self._qr_px:
            return
        self._qr_px = px
        self.qr_image.setFixedSize(px, px)
        self._last_qr_url = ""
        self._update_active_qr(force_animate=False)

    def _build_setup_card(self) -> QtWidgets.QWidget:
        self.controls_card = CardFrame(
            "Quick Session Setup",
            "Configure your live mode, room access, and protection before or during presenting.",
        )

        # Subblock 1: Session Mode
        mode_lbl = QtWidgets.QLabel("SESSION MODE", self.controls_card)
        mode_lbl.setObjectName("SectionEyebrow")
        self.mode_seg = SegmentedControl(MODE_SEGMENTS, self._motion, self._tokens, self.controls_card)
        self.mode_seg.selectionChanged.connect(self._on_mode_changed)
        self.mode_combo = StyledComboBox(self.controls_card, min_width=135, max_width=215)
        self.mode_combo.addItems(sorted(MODES))
        self.mode_combo.setVisible(False)
        self.mode_combo.currentTextChanged.connect(self._on_mode_changed)
        self.controls_card.body_layout.addWidget(mode_lbl)
        self.controls_card.body_layout.addWidget(self.mode_seg)

        # Subblock 2: Room Access & New Joiners
        access_lbl = QtWidgets.QLabel("ROOM ACCESS", self.controls_card)
        access_lbl.setObjectName("SectionEyebrow")
        self.room_mode_seg = SegmentedControl(
            ROOM_ACCESS_SEGMENTS, self._motion, self._tokens, self.controls_card
        )
        self.room_mode_seg.selectionChanged.connect(self._on_room_mode_changed)
        self.controls_card.body_layout.addWidget(access_lbl)
        self.controls_card.body_layout.addWidget(self.room_mode_seg)

        self._policy_container = QtWidgets.QWidget(self.controls_card)
        pol_lay = QtWidgets.QVBoxLayout(self._policy_container)
        pol_lay.setContentsMargins(0, 0, 0, 0)
        pol_lay.setSpacing(4)
        pol_lbl = QtWidgets.QLabel("NEW JOINERS POLICY (MULTI-CLIENT)", self._policy_container)
        pol_lbl.setObjectName("SectionEyebrow")
        self.policy_seg = SegmentedControl(
            POLICY_SEGMENTS, self._motion, self._tokens, self._policy_container
        )
        self.policy_seg.selectionChanged.connect(self._on_policy_changed)
        self.policy_combo = StyledComboBox(self._policy_container, min_width=135, max_width=215)
        self.policy_combo.addItems(sorted(VALID_JOIN_POLICIES))
        self.policy_combo.setVisible(False)
        self.policy_combo.currentTextChanged.connect(self._on_policy_changed)
        pol_lay.addWidget(pol_lbl)
        pol_lay.addWidget(self.policy_seg)
        self.controls_card.body_layout.addWidget(self._policy_container)

        # Subblock 3: Live Features (illuminated TogglePillButtons)
        feat_box = QtWidgets.QFrame(self.controls_card)
        feat_box.setObjectName("SubCard")
        feat_lay = QtWidgets.QVBoxLayout(feat_box)
        feat_lay.setContentsMargins(12, 10, 12, 10)
        feat_lay.setSpacing(8)
        feat_lbl = QtWidgets.QLabel("LIVE FEATURES", feat_box)
        feat_lbl.setObjectName("SectionEyebrow")
        feat_lay.addWidget(feat_lbl)

        t_grid = QtWidgets.QGridLayout()
        t_grid.setHorizontalSpacing(8)
        t_grid.setVerticalSpacing(8)
        self.quick_tls_chk = TogglePillButton("HTTPS / TLS", feat_box)
        self.quick_tls_chk.toggled.connect(self._on_quick_tls_toggled)
        self.quick_mdns_chk = TogglePillButton("mDNS (.local)", feat_box)
        self.quick_mdns_chk.toggled.connect(lambda v: self._on_quick_flag("mdns", v))
        self.quick_qa_chk = TogglePillButton(qt_text("Live Q&A"), feat_box)
        self.quick_qa_chk.toggled.connect(self._on_quick_qa_toggled)
        self.quick_rehearsal_chk = TogglePillButton("Rehearsal", feat_box)
        self.quick_rehearsal_chk.toggled.connect(self._on_quick_rehearsal_toggled)
        t_grid.addWidget(self.quick_tls_chk, 0, 0)
        t_grid.addWidget(self.quick_mdns_chk, 0, 1)
        t_grid.addWidget(self.quick_qa_chk, 1, 0)
        t_grid.addWidget(self.quick_rehearsal_chk, 1, 1)
        feat_lay.addLayout(t_grid)
        self.controls_card.body_layout.addWidget(feat_box)

        # Subblock 4: Display, PIN & Session Token
        sec_box = QtWidgets.QFrame(self.controls_card)
        sec_box.setObjectName("SubCard")
        sec_lay = QtWidgets.QVBoxLayout(sec_box)
        sec_lay.setContentsMargins(12, 10, 12, 10)
        sec_lay.setSpacing(10)
        sec_lbl = QtWidgets.QLabel("DISPLAY, PIN & TOKENS", sec_box)
        sec_lbl.setObjectName("SectionEyebrow")
        sec_lay.addWidget(sec_lbl)

        mon_row = QtWidgets.QHBoxLayout()
        mon_row.setSpacing(10)
        mon_row.addWidget(QtWidgets.QLabel("Monitor:", sec_box))
        self.monitor_combo = StyledComboBox(sec_box, min_width=120, max_width=190)
        self.monitor_combo.addItems(["auto", "primary"])
        self.monitor_combo.currentTextChanged.connect(self._on_monitor_changed)
        mon_row.addWidget(self.monitor_combo)

        self.pin_btn = QtWidgets.QPushButton("Join PIN: Off", sec_box)
        self.pin_btn.setObjectName("ChipBtn")
        self.pin_btn.setMinimumHeight(34)
        self.pin_btn.setIcon(get_icon("key", color=self._tokens.text))
        self.pin_btn.setToolTip("Set a manual Join PIN, generate a random PIN, or disable PIN")
        self.pin_btn.clicked.connect(self._open_pin_dialog)
        mon_row.addWidget(self.pin_btn)
        mon_row.addStretch(1)
        sec_lay.addLayout(mon_row)

        rot_row = QtWidgets.QHBoxLayout()
        rot_row.setSpacing(12)
        self.rotate_btn = QtWidgets.QPushButton("Rotate Token", sec_box)
        self.rotate_btn.setObjectName("ChipBtn")
        self.rotate_btn.setMinimumHeight(34)
        self.rotate_btn.setIcon(get_icon("refresh", color=self._tokens.text))
        self.rotate_btn.clicked.connect(self._rotate_token)
        self.kick_chk = AnimatedCheckBox(
            "Kick existing guests immediately", sec_box, motion=self._motion
        )
        rot_row.addWidget(self.rotate_btn)
        rot_row.addWidget(self.kick_chk)
        rot_row.addStretch(1)
        sec_lay.addLayout(rot_row)
        self.controls_card.body_layout.addWidget(sec_box)

        # Subblock 5: Session Actions (uniform button heights)
        act_lbl = QtWidgets.QLabel("SESSION ACTIONS", self.controls_card)
        act_lbl.setObjectName("SectionEyebrow")
        self.controls_card.body_layout.addWidget(act_lbl)

        self._sec_grid = QtWidgets.QGridLayout()
        self._sec_grid.setSpacing(8)
        self.reset_admin_btn = QtWidgets.QPushButton("Reset Admin")
        self.reset_admin_btn.setObjectName("ChipBtn")
        self.reset_admin_btn.setMinimumHeight(34)
        self.reset_admin_btn.setIcon(get_icon("shield", color=self._tokens.text))
        self.reset_admin_btn.clicked.connect(self._reset_admin_claim)

        self.panic_btn = QtWidgets.QPushButton("Panic Clear Overlay")
        self.panic_btn.setObjectName("WarnBtn")
        self.panic_btn.setMinimumHeight(34)
        self.panic_btn.setIcon(get_icon("eraser", color=self._tokens.warn_text))
        self.panic_btn.clicked.connect(self._panic_clear)

        self.purge_btn = QtWidgets.QPushButton("Purge Session")
        self.purge_btn.setObjectName("DangerBtn")
        self.purge_btn.setMinimumHeight(34)
        self.purge_btn.setIcon(get_icon("trash", color=self._tokens.err_text))
        self.purge_btn.clicked.connect(self._purge_session)

        self._sec_buttons = (self.reset_admin_btn, self.panic_btn, self.purge_btn)
        for i, w in enumerate(self._sec_buttons):
            self._sec_grid.addWidget(w, 0, i)
        self.controls_card.body_layout.addLayout(self._sec_grid)

        self.controls_card.body_layout.addStretch(1)

        # Bottom progressive-disclosure link to full Settings
        footer = QtWidgets.QHBoxLayout()
        footer.setSpacing(8)
        footer_hint = QtWidgets.QLabel(
            "Need TLS PEM paths, retention, or search preferences?", self.controls_card
        )
        footer_hint.setObjectName("MutedLabel")
        self.full_settings_btn = QtWidgets.QPushButton("All Settings →", self.controls_card)
        self.full_settings_btn.setObjectName("ChipBtn")
        self.full_settings_btn.setIcon(get_icon("settings", color=self._tokens.text))
        if self._on_open_settings is not None:
            self.full_settings_btn.clicked.connect(self._on_open_settings)
        footer.addWidget(footer_hint, 1)
        footer.addWidget(self.full_settings_btn)
        self.controls_card.body_layout.addLayout(footer)
        return self.controls_card

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        for seg in (self.role_seg, self.mode_seg, self.room_mode_seg, self.policy_seg):
            seg.set_theme(tokens)
        self.tls_badge.set_theme(tokens)
        self.copy_url_btn.setIcon(get_icon("copy", color=tokens.text))
        self.copy_mdns_btn.setIcon(get_icon("copy", color=tokens.text))
        self.open_url_btn.setIcon(get_icon("open", color=tokens.text))
        self.enable_tls_btn.setIcon(get_icon("shield", color=tokens.accent_text))
        self.full_settings_btn.setIcon(get_icon("settings", color=tokens.text))
        self.rotate_btn.setIcon(get_icon("refresh", color=tokens.text))
        self.pin_btn.setIcon(
            get_icon("key", color=tokens.accent_text if self._pin_enabled else tokens.text)
        )
        self.reset_admin_btn.setIcon(get_icon("shield", color=tokens.text))
        self.panic_btn.setIcon(get_icon("eraser", color=tokens.warn_text))
        self.purge_btn.setIcon(get_icon("trash", color=tokens.err_text))

    def refresh(self, snapshot: dict[str, Any], urls: dict[str, Any]) -> None:
        self._urls = urls
        self._syncing = True
        try:
            backend = self._get_backend()
            is_standby = bool(getattr(backend, "is_standby", False))

            mode = str(snapshot.get("mode") or "presentation")
            policy = str(snapshot.get("join_policy") or "allow")
            if self.mode_seg.current_key() != mode:
                self.mode_seg.set_current(mode, emit=False)
            if self.mode_combo.currentText() != mode:
                self.mode_combo.setCurrentText(mode)
            if self.policy_seg.current_key() != policy:
                self.policy_seg.set_current(policy, emit=False)
            if self.policy_combo.currentText() != policy:
                self.policy_combo.setCurrentText(policy)

            lock_ip_on = bool(snapshot.get("lock_ip", True))
            self._lock_ip_active = lock_ip_on
            want_room = "single" if lock_ip_on else "multi"
            if self.room_mode_seg.current_key() != want_room:
                self.room_mode_seg.set_current(want_room, emit=False)
            self._policy_container.setVisible(not lock_ip_on)

            monitors = snapshot.get("monitors") or []
            mon_ids = ["auto", "primary"] + [
                str(m.get("id"))
                for m in monitors
                if isinstance(m, dict) and m.get("id") not in ("auto", "primary")
            ]
            current_items = [self.monitor_combo.itemText(i) for i in range(self.monitor_combo.count())]
            if current_items != mon_ids:
                self.monitor_combo.clear()
                self.monitor_combo.addItems(mon_ids)
            sel_mon = str(snapshot.get("selected_monitor") or snapshot.get("target_monitor") or "auto")
            if self.monitor_combo.currentText() != sel_mon:
                self.monitor_combo.setCurrentText(sel_mon)

            clients = snapshot.get("clients") or []
            online = (
                0 if is_standby else sum(1 for c in clients if isinstance(c, dict) and c.get("online"))
            )
            ws_cnt = int(snapshot.get("ws_clients") or 0)
            sse_cnt = int(snapshot.get("sse_subscribers") or 0)
            if online > 0:
                self.tile_clients.set_value(
                    f"{online} online", f"{ws_cnt} WS · {sse_cnt} SSE · {len(clients)} total"
                )
            else:
                self.tile_clients.set_value(
                    "0 online",
                    f"{len(clients)} seen earlier" if clients else "Waiting for scan",
                )

            stage_val, stage_sub = _format_stage_tile(
                mode, snapshot, is_standby=is_standby, selected_monitor=sel_mon
            )
            self.tile_stage.set_value(stage_val, stage_sub)

            lat_val, lat_sub = _format_latency_tile(snapshot, is_standby=is_standby)
            self.tile_latency.set_value(lat_val, lat_sub)

            aud_val, aud_sub = _format_audience_tile(snapshot, is_standby=is_standby)
            self.tile_audience.set_value(aud_val, aud_sub)

            sec = as_dict(snapshot.get("security"))
            pin_info = as_dict(sec.get("pin"))
            is_tls = bool(snapshot.get("is_tls") or snapshot.get("tls_sha256") or sec.get("tls"))
            pin_on = bool(pin_info.get("enabled", sec.get("pin_enabled", False)))
            pin_val = str(pin_info.get("pin") or sec.get("join_pin") or "")
            self._pin_enabled = pin_on
            self._current_pin = pin_val
            if pin_on and pin_val:
                self.pin_btn.setText(f"Join PIN: {pin_val}")
            elif pin_on:
                self.pin_btn.setText("Join PIN: ON")
            else:
                self.pin_btn.setText("Join PIN: Off")
            self.pin_btn.setIcon(
                get_icon("key", color=self._tokens.accent_text if pin_on else self._tokens.text)
            )

            self.quick_tls_chk.setChecked(is_tls)
            mdns_obj = as_dict(snapshot.get("mdns"))
            self.quick_mdns_chk.setChecked(bool(mdns_obj.get("active", mdns_obj.get("enabled", False))))
            qa_obj = as_dict(snapshot.get("qa"))
            self.quick_qa_chk.setChecked(bool(qa_obj.get("enabled", False)))
            reh_obj = as_dict(snapshot.get("rehearsal"))
            self.quick_rehearsal_chk.setChecked(bool(reh_obj.get("enabled", False)))

            mdns_url = str(urls.get("mdns") or "")
            self.mdns_label.setText(f"mDNS: {mdns_url}" if mdns_url else "mDNS: disabled / unavailable")
            self.copy_mdns_btn.setVisible(bool(mdns_url))

            fp = str(urls.get("tls_sha256") or "")
            if is_tls:
                self.tls_badge.setText("HTTPS · TLS")
                self.tls_badge.apply_tone("ok", self._tokens)
                self.tls_fp_label.setText(f"SHA-256: {fp}" if fp else "Encrypted LAN transport")
                self.enable_tls_btn.setVisible(False)
                self.inspect_tls_btn.setVisible(True)
                self.copy_tls_btn.setVisible(bool(fp))
            else:
                self.tls_badge.setText("HTTP")
                self.tls_badge.apply_tone("warn", self._tokens)
                self.tls_fp_label.setText("Unencrypted LAN session")
                self.enable_tls_btn.setVisible(True)
                self.inspect_tls_btn.setVisible(False)
                self.copy_tls_btn.setVisible(False)

            self._update_active_qr()
        finally:
            self._syncing = False

    def _active_qr_url(self) -> str:
        role = self.role_seg.current_key()
        if role == "one_use":
            return self._one_use_url or str(self._urls.get("remote") or "")
        return str(self._urls.get(role) or self._urls.get("remote") or "")

    def _on_role_selected(self, role: str) -> None:
        hints = {
            "remote": "Primary phone/tablet remote control URL",
            "admin": "Single-use Admin QR (1st scan claims Admin; 2nd scan rejected until Reset)",
            "co_presenter": "Co-Presenter invite link (slides, pointer & stage handoff)",
            "moderator": "Moderator invite link (Q&A approval & triage only)",
            "viewer": "Read-only Viewer & Live Audience Q&A link",
            "one_use": "Single-use 3-minute invite token (exchanges for session cookie)",
        }
        self.qr_role_hint.setText(hints.get(role, ""))
        self.mint_btn.setVisible(role == "one_use")
        if role == "one_use" and not self._one_use_url:
            self._mint_one_use()
        else:
            self._update_active_qr(force_animate=True)

    def _update_active_qr(self, *, force_animate: bool = False) -> None:
        url = self._active_qr_url()
        if not url:
            return
        self.url_label.setText(url)
        if url != self._last_qr_url or force_animate:
            self._last_qr_url = url
            pix = render_qr_matrix_to_pixmap(url, size_px=self._qr_px)
            self.qr_image.setPixmap(pix)
            animate_qr_reveal(self.qr_image, self._motion)

    def _mint_one_use(self) -> None:
        def _work() -> dict[str, Any]:
            return self._get_backend().mint_one_use_invite(role="presenter")

        def _done(res: Any) -> None:
            if isinstance(res, dict) and res.get("url"):
                self._one_use_url = str(res["url"])
                self._update_active_qr(force_animate=True)
                self._notify("Minted single-use QR invite (valid 3 min).", "ok")

        self._runner.submit(_work, on_done=_done, on_error=lambda e: self._notify(e, "err"))

    def _copy_active_url(self) -> None:
        url = self._active_qr_url()
        if url:
            QtWidgets.QApplication.clipboard().setText(url)
            self._notify("Copied URL to clipboard.", "ok")

    def _open_active_url(self) -> None:
        url = self._active_qr_url()
        if url:
            webbrowser.open(url)

    def _copy_mdns_url(self) -> None:
        mdns = str(self._urls.get("mdns") or "")
        if mdns:
            QtWidgets.QApplication.clipboard().setText(mdns)
            self._notify("Copied .local URL.", "ok")

    def _copy_tls_fp(self) -> None:
        fp = str(self._urls.get("tls_sha256") or "")
        if fp:
            QtWidgets.QApplication.clipboard().setText(fp)
            self._notify("Copied TLS SHA-256 fingerprint.", "ok")

    def _on_mode_changed(self, mode: str) -> None:
        if self._syncing or not mode:
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"Switched mode to {mode}.", "ok")

        self._runner.submit(
            lambda: self._get_backend().set_mode(mode),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _on_room_mode_changed(self, key: str) -> None:
        if self._syncing:
            return
        want_lock = key == "single"
        if want_lock == self._lock_ip_active:
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(
                "Single-Client mode enabled." if want_lock else "Multi-Client mode enabled.",
                "ok",
            )

        self._runner.submit(
            lambda: self._get_backend().set_lock_ip(want_lock),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _on_policy_changed(self, policy: str) -> None:
        if self._syncing or not policy:
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"Join policy set to {policy}.", "ok")

        self._runner.submit(
            lambda: self._get_backend().set_join_policy(policy),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _on_monitor_changed(self, monitor: str) -> None:
        if self._syncing or not monitor:
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"Target monitor: {monitor}.", "ok")

        self._runner.submit(
            lambda: self._get_backend().set_monitor(monitor),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _on_quick_tls_toggled(self, checked: bool) -> None:
        if self._syncing:
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify("HTTPS / TLS enabled live." if checked else "Switched back to HTTP.", "ok")

        self._runner.submit(
            lambda: self._get_backend().apply_live_config({"tls": bool(checked)}),
            on_done=_done,
            on_error=lambda e: (self._on_mutated(), self._notify(f"TLS toggle failed: {e}", "err")),
        )

    def _on_quick_flag(self, flag: str, checked: bool) -> None:
        if self._syncing:
            return
        self._runner.submit(
            lambda: self._get_backend().set_feature_flag(flag, checked),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify(f"{flag}: {'ON' if checked else 'OFF'}.", "info"),
            ),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _on_quick_qa_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._runner.submit(
            lambda: self._get_backend().set_qa_enabled(checked),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify("Live Q&A enabled." if checked else "Live Q&A disabled.", "info"),
            ),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _on_quick_rehearsal_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        act = "start" if checked else "disable"
        self._runner.submit(
            lambda: self._get_backend().control_rehearsal(act),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify("Rehearsal started." if checked else "Rehearsal stopped.", "info"),
            ),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _open_pin_dialog(self) -> None:
        dlg = JoinPinDialog(
            self._tokens,
            self._motion,
            enabled=self._pin_enabled,
            current_pin=self._current_pin,
            parent=self,
        )
        if dlg.exec() != int(QtWidgets.QDialog.DialogCode.Accepted):
            return
        if dlg.result_action == "disable":
            self._apply_pin_change(enable=False, pin=None)
        elif dlg.result_action == "enable":
            self._apply_pin_change(enable=True, pin=dlg.result_pin or None)

    def _apply_pin_change(self, *, enable: bool, pin: str | None) -> None:
        def _done(res: Any) -> None:
            self._on_mutated()
            if isinstance(res, dict) and res.get("enabled", res.get("pin_enabled")):
                code = res.get("pin") or res.get("join_pin") or "active"
                self._notify(f"Join PIN active: {code} (Admin stays unlocked)", "ok")
            else:
                self._notify("Join PIN disabled.", "info")

        self._runner.submit(
            lambda: self._get_backend().toggle_join_pin(enable=enable, pin=pin),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _toggle_pin(self) -> None:
        """Open the Join PIN configuration modal (also triggered from Command Palette)."""
        self._open_pin_dialog()

    def _reset_admin_claim(self) -> None:
        if not confirm_danger(
            self,
            "Reset Claimed Admin?",
            "Clears the active Admin claim so the next Admin QR scan can claim Admin rights.",
            confirm_label="Reset Admin",
        ):
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify("Admin claim reset. Next Admin QR scan can claim Admin.", "ok")

        self._runner.submit(
            lambda: self._get_backend().reset_admin_claim(),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _rotate_token(self) -> None:
        kick = self.kick_chk.isChecked()
        if not confirm_danger(
            self,
            "Rotate Session Token?",
            "Generates a brand-new URL token and QR code."
            + (
                " Existing guests will be kicked immediately."
                if kick
                else " Existing guests get a 60s grace window."
            ),
            confirm_label="Rotate Token",
        ):
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            pulse_card_feedback(self.qr_card, self._motion)
            self._notify("Session token rotated and QR refreshed.", "ok")

        self._runner.submit(
            lambda: self._get_backend().rotate_token(kick_existing=kick),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _release_ip_lock(self) -> None:
        if self._lock_ip_active:

            def _done_release(rel: Any) -> None:
                self._on_mutated()
                self._notify(
                    f"Switched to Multi-Client mode (released {rel})."
                    if rel
                    else "Switched to Multi-Client mode.",
                    "ok",
                )

            self._runner.submit(
                lambda: self._get_backend().release_ip_lock(),
                on_done=_done_release,
                on_error=lambda e: self._notify(e, "err"),
            )
        else:

            def _done_enable(_res: Any) -> None:
                self._on_mutated()
                self._notify("Switched to Single-Client mode.", "ok")

            self._runner.submit(
                lambda: self._get_backend().set_lock_ip(True),
                on_done=_done_enable,
                on_error=lambda e: self._notify(e, "err"),
            )

    def _panic_clear(self) -> None:
        def _done(cleared: Any) -> None:
            pulse_card_feedback(self.controls_card, self._motion)
            self._on_mutated()
            self._notify(f"Panic cleared overlay & {cleared} ink stroke(s).", "warn")

        self._runner.submit(
            lambda: self._get_backend().panic_clear_overlay(),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _purge_session(self) -> None:
        if not confirm_danger(
            self,
            "Purge Live Session Data?",
            "Clears all audience Q&A items, ink strokes, and buffered logs for this session.",
            confirm_label="Purge Session",
        ):
            return

        def _done(_r: Any) -> None:
            pulse_card_feedback(self.controls_card, self._motion)
            self._on_mutated()
            self._notify("Session Q&A, strokes, and logs purged.", "ok")

        self._runner.submit(
            lambda: self._get_backend().purge_session(),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _copy_debug(self) -> None:
        backend = self._get_backend()
        if isinstance(backend, InProcessBackend):
            text = build_sanitized_debug_summary(backend.state, remote_url=backend.remote_url)
        else:
            import json

            snap = backend.snapshot()
            snap.pop("token", None)
            text = json.dumps(snap, indent=2, sort_keys=True)
        QtWidgets.QApplication.clipboard().setText(text)
        self._notify("Copied sanitized debug JSON (tokens redacted).", "ok")

    def _export_debug_bundle(self) -> None:
        dest, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Export Sanitized Debug Bundle",
            "slider-debug-bundle.zip",
            "ZIP Archive (*.zip)",
        )
        if not dest:
            return
        backend = self._get_backend()
        state = backend.state if isinstance(backend, InProcessBackend) else None
        self._runner.submit(
            lambda: create_debug_bundle(Path(dest), live_state=state),
            on_done=lambda p: self._notify(f"Exported sanitized bundle to {p}", "ok"),
            on_error=lambda e: self._notify(f"Export failed: {e}", "err"),
        )

    def _purge_local_traces(self) -> None:
        if not confirm_danger(
            self,
            "Purge All Local Slider Traces?",
            "Deletes local deck caches, trust store, GUI preferences, logs, and session files on this computer.",
            confirm_label=qt_text("Purge All Traces"),
        ):
            return
        self._runner.submit(
            purge_all_local_traces,
            on_done=lambda r: self._notify(
                f"Purged {r.get('removed_count', 0)} local trace path(s).", "ok"
            ),
            on_error=lambda e: self._notify(f"Purge error: {e}", "err"),
        )
