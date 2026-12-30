"""Clients & Trust Workbench with in-place inline-expandable cards, sorting & Host RBAC parity."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from .._search import normalize_search_mode
from .animations import MotionConfig
from .bridge import CockpitBackend
from .icons import get_icon
from .models import ClientsFilterProxyModel, ClientsTableModel
from .theme import ThemeTokens, parse_qcolor
from .widgets import (
    CardFrame,
    EmptyStateWidget,
    FlowContainer,
    HelpHintButton,
    PillBadge,
    SegmentedControl,
    StyledComboBox,
    attach_search_icon,
    cap_field,
    confirm_danger,
    update_search_icon_theme,
)

CLIENT_FILTER_TAGS: tuple[tuple[str, str], ...] = (
    ("all", "All"),
    ("online", "Online"),
    ("offline", "Offline"),
    ("admin", "Admin"),
    ("moderator", "Moderator"),
    ("presenter", "Presenter"),
    ("viewer", "Viewer"),
    ("muted", "Muted"),
    ("unmuted", "Unmuted"),
    ("banned", "Banned"),
    ("trusted", "Trusted"),
)

_EXCLUSIVE_PAIRS: dict[str, str] = {
    "online": "offline",
    "offline": "online",
    "muted": "unmuted",
    "unmuted": "muted",
}

SEARCH_MODE_TOGGLE: tuple[tuple[str, str], ...] = (
    ("regular", "Regular"),
    ("fuzzy", "Fuzzy"),
)

SORT_CHOICES: tuple[tuple[str, str], ...] = (
    ("last_active", "Last Active"),
    ("requests", "Most Requests"),
    ("rate", "Activity Rate"),
    ("name", "Name"),
    ("role", "Role"),
)

_ROLE_ORDER: dict[str, int] = {
    "host": 0,
    "admin": 1,
    "moderator": 2,
    "presenter": 3,
    "client": 3,
    "viewer": 4,
}


def role_visual_spec(role: str, tokens: ThemeTokens) -> tuple[str, str, str, str]:
    """Return ``(tone_key, border_hex, soft_bg_rgba, text_hex)`` for a client role."""
    clean = (role or "presenter").strip().lower()
    if clean in ("host", "admin"):
        return (
            "accent",
            tokens.accent_hover if tokens.is_dark else tokens.accent,
            tokens.accent_soft,
            tokens.accent_text,
        )
    if clean == "moderator":
        return (
            "purple",
            "#c084fc" if tokens.is_dark else "#7e22ce",
            "rgba(168, 85, 247, 0.16)" if tokens.is_dark else "rgba(126, 34, 206, 0.10)",
            "#d8b4fe" if tokens.is_dark else "#6b21a8",
        )
    if clean == "viewer":
        return ("info", tokens.info, tokens.info_bg, tokens.info_text)
    return ("ok", tokens.ok, tokens.ok_bg, tokens.ok_text)


def format_duration_human(raw_seconds: Any) -> str:
    """Format elapsed seconds into concise human durations (e.g. ``31m 40s ago``)."""
    if raw_seconds is None:
        return "—"
    try:
        sec = max(0, int(float(raw_seconds)))
    except (TypeError, ValueError):
        return "—"
    if sec < 3:
        return "Just now"
    if sec < 60:
        return f"{sec}s ago"
    days, rem_d = divmod(sec, 86400)
    hrs, rem_h = divmod(rem_d, 3600)
    mins, s = divmod(rem_h, 60)
    if days > 0:
        return f"{days}d {hrs}h ago" if hrs else f"{days}d ago"
    if hrs > 0:
        return f"{hrs}h {mins}m ago" if mins else f"{hrs}h ago"
    return f"{mins}m {s}s ago" if s else f"{mins}m ago"


def _device_icon_name(client: dict[str, Any]) -> str:
    dtype = str(client.get("device_type") or "").lower()
    if dtype == "mobile":
        return "phone"
    if dtype == "tablet":
        return "tablet"
    if dtype == "laptop":
        return "laptop"
    if dtype == "desktop":
        return "desktop"
    dev = str(client.get("device") or "").lower()
    host = str(client.get("hostname") or "").lower()
    if "ipad" in dev or "ipad" in host or "tab" in host:
        return "tablet"
    if any(k in dev or k in host for k in ("android", "iphone", "ios", "mobile", "pixel")):
        return "phone"
    if "macos" in dev or "macbook" in host or "chromeos" in dev or "thinkpad" in host:
        return "laptop"
    return "desktop"


def _client_vendor(client: dict[str, Any]) -> str:
    return str(client.get("vendor") or client.get("mac_vendor") or "").strip()


def _client_rate(client: dict[str, Any]) -> int:
    val = client.get("action_rate")
    if val is None:
        val = client.get("requests_per_min", 0)
    return int(val or 0)


def _client_strokes(client: dict[str, Any]) -> int:
    val = client.get("paint_strokes")
    if val is None:
        val = client.get("stroke_count", 0)
    return int(val or 0)


def _client_transport(client: dict[str, Any]) -> str:
    if not client.get("online"):
        return "Offline"
    if "ws" in client:
        return "WS" if client.get("ws") else "HTTP"
    return str(client.get("transport") or "HTTP").upper()


class _StatusDot(QtWidgets.QWidget):
    """Crisp 10px online/offline status dot for client cards."""

    def __init__(self, color_hex: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = QtGui.QColor(color_hex)
        self.setFixedSize(12, 12)

    def set_color(self, color_hex: str) -> None:
        col = QtGui.QColor(color_hex)
        if col != self._color:
            self._color = col
            self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(QtCore.QRectF(2.0, 2.0, 8.0, 8.0))
        painter.end()


class ClientCardWidget(QtWidgets.QFrame):
    """In-place updatable client card with smooth inline animated expand tray & Host controls."""

    toggledExpand = QtCore.Signal(str, bool)
    roleChanged = QtCore.Signal(str, str)
    muteRequested = QtCore.Signal(str, object)  # (ip, duration_s | None)
    kickRequested = QtCore.Signal(str)
    banRequested = QtCore.Signal(str, bool)
    clearPaintsRequested = QtCore.Signal(str)
    paintBlockRequested = QtCore.Signal(str, bool)
    trustRequested = QtCore.Signal(str, str, bool)  # (mac, label, want_trust)
    transferRequested = QtCore.Signal(str)

    def __init__(
        self,
        client: dict[str, Any],
        tokens: ThemeTokens,
        motion: MotionConfig,
        *,
        expanded: bool = False,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._client = dict(client)
        self._tokens = tokens
        self._motion = motion
        self._expanded = bool(expanded)
        self._last_sig: tuple[Any, ...] = ()
        self._hover_progress = 0.0
        self.setObjectName("ClientCard")
        self.setProperty("selected", self._expanded)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Maximum,
        )

        self._hover_anim = QtCore.QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(6)

        # Compact full-width list row header (clickable to expand/collapse inline actions)
        self._header_wrap = QtWidgets.QWidget(self)
        self._header_wrap.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        hdr = QtWidgets.QHBoxLayout(self._header_wrap)
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(8)

        self._dot = _StatusDot(tokens.ok, self._header_wrap)
        self._dev_icon = QtWidgets.QLabel(self._header_wrap)
        self._dev_icon.setFixedSize(20, 20)
        self._name_lbl = QtWidgets.QLabel("", self._header_wrap)
        self._name_lbl.setObjectName("CardTitle")
        self._ip_lbl = QtWidgets.QLabel("", self._header_wrap)
        self._ip_lbl.setObjectName("MonoLabel")

        self._role_badge = PillBadge("Presenter", tokens, tone="ok", parent=self._header_wrap)
        self._os_badge = PillBadge("Browser", tokens, tone="neutral", parent=self._header_wrap)
        self._transport_badge = PillBadge("WS", tokens, tone="ok", parent=self._header_wrap)
        self._trusted_badge = PillBadge("Trusted", tokens, tone="info", parent=self._header_wrap)
        self._muted_badge = PillBadge("Muted", tokens, tone="warn", parent=self._header_wrap)
        self._banned_badge = PillBadge("Banned", tokens, tone="err", parent=self._header_wrap)
        self._paint_blk_badge = PillBadge("No Draw", tokens, tone="warn", parent=self._header_wrap)

        self._meta_lbl = QtWidgets.QLabel("", self._header_wrap)
        self._meta_lbl.setObjectName("MutedLabel")
        self._mac_help_btn = HelpHintButton(
            "MAC addresses are only visible on the same Layer-2 LAN subnet; routers, VPNs, or OS privacy settings hide remote MACs.",
            self._header_wrap,
        )

        self._expand_btn = QtWidgets.QPushButton("Details", self._header_wrap)
        self._expand_btn.setObjectName("GhostBtn")
        self._expand_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self._expand_btn.clicked.connect(
            lambda _c=False: self.set_expanded(not self._expanded, emit=True)
        )

        hdr.addWidget(self._dot)
        hdr.addWidget(self._dev_icon)
        hdr.addWidget(self._name_lbl)
        hdr.addWidget(self._ip_lbl)
        for badge in (
            self._role_badge,
            self._os_badge,
            self._transport_badge,
            self._trusted_badge,
            self._muted_badge,
            self._banned_badge,
            self._paint_blk_badge,
        ):
            hdr.addWidget(badge)
        hdr.addStretch(1)
        hdr.addWidget(self._meta_lbl)
        hdr.addWidget(self._mac_help_btn)
        hdr.addWidget(self._expand_btn)
        root.addWidget(self._header_wrap)

        # Animated inline expandable details & Host action tray
        self._details_wrap = QtWidgets.QWidget(self)
        self._details_wrap.setMaximumHeight(16777215 if self._expanded else 0)
        det_lay = QtWidgets.QVBoxLayout(self._details_wrap)
        det_lay.setContentsMargins(0, 6, 0, 2)
        det_lay.setSpacing(8)

        sep = QtWidgets.QFrame(self._details_wrap)
        sep.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        sep.setStyleSheet(f"background: {tokens.border}; max-height: 1px; border: none;")
        self._sep = sep
        det_lay.addWidget(sep)

        self._detail_info_lbl = QtWidgets.QLabel("", self._details_wrap)
        self._detail_info_lbl.setObjectName("MutedLabel")
        self._detail_info_lbl.setWordWrap(True)
        self._detail_info_lbl.setTextInteractionFlags(
            QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
        )
        det_lay.addWidget(self._detail_info_lbl)

        self._actions_wrap = QtWidgets.QWidget(self._details_wrap)
        act_flow = FlowContainer(h_spacing=6, v_spacing=6, parent=self._actions_wrap)

        self._role_combo = StyledComboBox(self._actions_wrap, min_width=118, max_width=146)
        self._role_combo.addItem("Presenter", "presenter")
        self._role_combo.addItem("Moderator", "moderator")
        self._role_combo.addItem("Viewer", "viewer")
        self._role_combo.setToolTip("Select a role to apply immediately")
        self._role_combo.currentIndexChanged.connect(self._on_role_selected)

        # Animated StyledComboBox Mute dropdown (same smooth floating popup as Role selector)
        self._mute_combo = StyledComboBox(self._actions_wrap, min_width=136, max_width=176)
        self._mute_combo.setToolTip("Mute or unmute this client")
        self._mute_combo.currentIndexChanged.connect(self._on_mute_selected)
        self._populate_mute_combo(muted=False, mute_rem=0)

        self._kick_btn = QtWidgets.QPushButton("Kick", self._actions_wrap)
        self._kick_btn.setObjectName("WarnBtn")
        self._kick_btn.clicked.connect(lambda _c=False: self.kickRequested.emit(self.client_ip))

        self._ban_btn = QtWidgets.QPushButton("Ban", self._actions_wrap)
        self._ban_btn.setObjectName("DangerBtn")
        self._ban_btn.clicked.connect(
            lambda _c=False: self.banRequested.emit(self.client_ip, not bool(self._client.get("banned")))
        )

        self._clear_paints_btn = QtWidgets.QPushButton("Clear Paints", self._actions_wrap)
        self._clear_paints_btn.setObjectName("ChipBtn")
        self._clear_paints_btn.clicked.connect(
            lambda _c=False: self.clearPaintsRequested.emit(self.client_ip)
        )

        self._block_draw_btn = QtWidgets.QPushButton("Block Drawing", self._actions_wrap)
        self._block_draw_btn.setObjectName("ChipBtn")
        self._block_draw_btn.clicked.connect(
            lambda _c=False: self.paintBlockRequested.emit(
                self.client_ip, not bool(self._client.get("paint_blocked"))
            )
        )

        self._trust_btn = QtWidgets.QPushButton("Trust MAC", self._actions_wrap)
        self._trust_btn.setObjectName("ChipBtn")
        self._trust_btn.clicked.connect(self._emit_trust)

        self._transfer_btn = QtWidgets.QPushButton("Make Admin", self._actions_wrap)
        self._transfer_btn.setObjectName("ChipBtn")
        self._transfer_btn.clicked.connect(lambda _c=False: self.transferRequested.emit(self.client_ip))

        for w in (
            self._role_combo,
            self._mute_combo,
            self._kick_btn,
            self._ban_btn,
            self._clear_paints_btn,
            self._block_draw_btn,
            self._trust_btn,
            self._transfer_btn,
        ):
            act_flow.add_widget(w)

        aw_lay = QtWidgets.QVBoxLayout(self._actions_wrap)
        aw_lay.setContentsMargins(0, 0, 0, 0)
        aw_lay.addWidget(act_flow)
        det_lay.addWidget(self._actions_wrap)
        root.addWidget(self._details_wrap)

        self._expand_anim = QtCore.QPropertyAnimation(self._details_wrap, b"maximumHeight", self)
        self._expand_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._expand_anim.finished.connect(self._on_expand_anim_finished)
        self.update_client(client, tokens)

    def _get_hover_progress(self) -> float:
        return self._hover_progress

    def _set_hover_progress(self, val: float) -> None:
        self._hover_progress = max(0.0, min(1.0, float(val)))
        self.update()

    hoverProgress = QtCore.Property(float, _get_hover_progress, _set_hover_progress)

    def _animate_hover(self, entering: bool) -> None:
        target = 1.0 if entering else 0.0
        dur = self._motion.duration(140 if entering else 170)
        self._hover_anim.stop()
        if dur <= 0:
            self._hover_progress = target
            self.update()
            return
        self._hover_anim.setDuration(dur)
        self._hover_anim.setStartValue(self._hover_progress)
        self._hover_anim.setEndValue(target)
        self._hover_anim.start()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._animate_hover(True)
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._animate_hover(False)
        super().leaveEvent(event)

    def _effective_role_key(self) -> str:
        role = str(self._client.get("role") or "presenter").lower()
        if bool(self._client.get("is_host")) or role == "host":
            return "host"
        if bool(self._client.get("is_admin")) or role == "admin":
            return "admin"
        return role

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        _tone, border_hex, _soft_bg, _text_hex = role_visual_spec(
            self._effective_role_key(), self._tokens
        )
        base_col = parse_qcolor(border_hex, QtGui)
        rect = QtCore.QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)

        # Ultra-subtle role-tinted hover wash preserving sharp text legibility in all themes
        if self._hover_progress > 0.01:
            fill = QtGui.QColor(base_col)
            fill.setAlpha(round((8 if self._tokens.is_dark else 10) * self._hover_progress))
            p.setBrush(fill)
        else:
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)

        # Crisp full rounded role border: visible at rest, brightens cleanly on hover or selection
        rest_alpha = 205 if self._expanded else (118 if self._tokens.is_dark else 135)
        hover_boost = round((245 - rest_alpha) * self._hover_progress)
        bd = QtGui.QColor(base_col)
        bd.setAlpha(min(255, rest_alpha + hover_boost))
        pen_w = 1.75 if self._expanded else (1.35 + 0.45 * self._hover_progress)
        p.setPen(QtGui.QPen(bd, pen_w))
        p.drawRoundedRect(rect, 12.0, 12.0)
        p.end()

    def _on_role_selected(self, index: int) -> None:
        role_val = str(self._role_combo.itemData(index) or "").strip().lower()
        if not role_val:
            return
        cur_role = str(self._client.get("role") or "presenter").lower()
        if role_val != cur_role:
            self.roleChanged.emit(self.client_ip, role_val)

    def _populate_mute_combo(self, *, muted: bool, mute_rem: int) -> None:
        self._mute_combo.blockSignals(True)
        self._mute_combo.clear()
        if muted:
            if mute_rem > 0:
                mins, secs = divmod(mute_rem, 60)
                rem = f"{mins}m {secs:02d}s" if mins > 0 else f"{secs}s"
                self._mute_combo.addItem(f"Muted · {rem}", "__noop__")
            else:
                self._mute_combo.addItem("Muted", "__noop__")
            self._mute_combo.addItem("Unmute", "unmute")
            self._mute_combo.addItem("Mute 2 min", "120")
            self._mute_combo.addItem("Mute 5 min", "300")
            self._mute_combo.addItem("Mute 15 min", "900")
        else:
            self._mute_combo.addItem("Mute", "__noop__")
            self._mute_combo.addItem("Mute indefinitely", "indef")
            self._mute_combo.addItem("Mute 2 min", "120")
            self._mute_combo.addItem("Mute 5 min", "300")
            self._mute_combo.addItem("Mute 15 min", "900")
        self._mute_combo.setCurrentIndex(0)
        self._mute_combo.blockSignals(False)

    def _on_mute_selected(self, index: int) -> None:
        action = str(self._mute_combo.itemData(index) or "__noop__")
        if action == "__noop__":
            return
        self._mute_combo.blockSignals(True)
        self._mute_combo.setCurrentIndex(0)
        self._mute_combo.blockSignals(False)
        if action == "unmute":
            if bool(self._client.get("muted")):
                self.muteRequested.emit(self.client_ip, None)
            return
        if action == "indef":
            if not bool(self._client.get("muted")):
                self.muteRequested.emit(self.client_ip, None)
            return
        with contextlib.suppress(ValueError):
            self.muteRequested.emit(self.client_ip, float(action))

    def _on_expand_anim_finished(self) -> None:
        if self._expanded:
            self._details_wrap.setMaximumHeight(16777215)

    def _emit_trust(self) -> None:
        mac = str(self._client.get("mac") or "").strip()
        if not mac or mac.lower() == "unavailable":
            return
        lbl = str(self._client.get("display_name") or "")
        self.trustRequested.emit(mac, lbl, not bool(self._client.get("trusted")))

    @property
    def client_ip(self) -> str:
        return str(self._client.get("ip") or "")

    @property
    def is_expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, expanded: bool, *, emit: bool = False) -> None:
        want = bool(expanded)
        if want == self._expanded:
            return
        self._expanded = want
        self.setProperty("selected", want)
        self.style().unpolish(self)
        self.style().polish(self)
        self._expand_btn.setText("Hide" if want else "Details")
        dur = self._motion.duration(170)
        target_h = max(84, self._details_wrap.sizeHint().height()) if want else 0
        self._expand_anim.stop()
        if dur <= 0:
            self._details_wrap.setMaximumHeight(16777215 if want else 0)
        else:
            start_h = self._details_wrap.height() if not want else 0
            self._expand_anim.setDuration(dur)
            self._expand_anim.setStartValue(start_h)
            self._expand_anim.setEndValue(target_h)
            self._expand_anim.start()
        if emit:
            self.toggledExpand.emit(self.client_ip, want)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._last_sig = ()
        self._sep.setStyleSheet(f"background: {tokens.border}; max-height: 1px; border: none;")
        self.update_client(self._client, tokens)

    def update_client(self, client: dict[str, Any], tokens: ThemeTokens | None = None) -> None:
        """Update labels and badges in-place without recreating widgets (zero hover flicker)."""
        if tokens is not None:
            self._tokens = tokens
        self._client = dict(client)
        tk = self._tokens
        role = str(client.get("role") or "presenter").lower()
        is_host = bool(client.get("is_host")) or role == "host"
        is_admin = bool(client.get("is_admin")) or role == "admin"
        is_banned = bool(client.get("banned"))
        is_muted = bool(client.get("muted"))
        mute_rem = int(client.get("mute_remaining_s") or 0)
        is_online = bool(client.get("online"))
        is_trusted = bool(client.get("trusted"))
        is_paint_blk = bool(client.get("paint_blocked"))
        mac = str(client.get("mac") or "").strip()
        has_mac = bool(mac and mac.lower() != "unavailable")
        vendor = _client_vendor(client)
        rate = _client_rate(client)
        reqs = int(client.get("requests") or 0)
        strokes = _client_strokes(client)
        transport = _client_transport(client)
        last_seen = format_duration_human(client.get("last_seen_ago_s"))
        last_act = str(client.get("last_action") or "No actions yet")
        name = str(client.get("display_name") or client.get("ip") or "Client")
        ip = str(client.get("ip") or "")

        sig = (
            name,
            ip,
            role,
            is_host,
            is_admin,
            is_banned,
            is_muted,
            mute_rem,
            is_online,
            is_trusted,
            is_paint_blk,
            mac,
            vendor,
            rate,
            reqs,
            strokes,
            transport,
            last_seen,
            last_act,
            str(client.get("device") or ""),
            str(client.get("device_type") or ""),
            tk.name,
        )
        if sig == self._last_sig:
            return
        self._last_sig = sig

        self._dot.set_color(tk.ok if is_online else tk.muted)
        self._dev_icon.setPixmap(
            get_icon(_device_icon_name(client), color=tk.accent_text).pixmap(18, 18)
        )
        self._name_lbl.setText(name)
        self._ip_lbl.setText(ip if ip and ip != name else "")
        self._ip_lbl.setVisible(bool(ip and ip != name))

        role_lbl = "Host" if is_host else ("Admin" if is_admin else role.capitalize())
        role_tone, _rb, _rs, _rt = role_visual_spec(
            "host" if is_host else ("admin" if is_admin else role), tk
        )
        self._role_badge.setText(role_lbl)
        self._role_badge.apply_tone(role_tone, tk)
        self.update()
        device_str = str(client.get("device") or "").strip()
        self._os_badge.setVisible(bool(device_str))
        if device_str:
            self._os_badge.setText(device_str)
            self._os_badge.apply_tone("neutral", tk)
        self._transport_badge.setText(transport)
        self._transport_badge.apply_tone("ok" if is_online else "neutral", tk)
        self._trusted_badge.setVisible(is_trusted)
        self._trusted_badge.apply_tone("info", tk)
        self._muted_badge.setVisible(is_muted)
        if is_muted:
            if mute_rem > 0:
                mins, secs = divmod(mute_rem, 60)
                rem_txt = f"{mins}m {secs:02d}s" if mins > 0 else f"{secs}s"
                self._muted_badge.setText(f"Muted · {rem_txt}")
            else:
                self._muted_badge.setText("Muted")
        self._muted_badge.apply_tone("warn", tk)
        self._banned_badge.setVisible(is_banned)
        self._banned_badge.apply_tone("err", tk)
        self._paint_blk_badge.setVisible(is_paint_blk)
        self._paint_blk_badge.apply_tone("warn", tk)

        mac_part = f"MAC: {mac}" + (f" ({vendor})" if vendor else "") if has_mac else "MAC: N/A"
        self._mac_help_btn.setVisible(not has_mac)
        if not has_mac and client.get("mac_unavailable_reason"):
            self._mac_help_btn.set_hint_text(str(client["mac_unavailable_reason"]))
            self._mac_help_btn.setToolTip("")

        host_str = str(client.get("hostname") or "").strip()
        meta_parts = []
        if host_str:
            meta_parts.append(host_str)
        meta_parts.append(f"{reqs} reqs")
        if rate > 0:
            meta_parts.append(f"{rate}/min")
        if strokes > 0:
            meta_parts.append(f"{strokes} strokes")
        meta_parts.append(last_seen)
        self._meta_lbl.setText("  ·  ".join(meta_parts))

        device_full = device_str or "Browser"
        rand_note = " (Randomized)" if client.get("mac_randomized") else ""
        self._detail_info_lbl.setText(
            f"{mac_part}{rand_note}  ·  OS/Browser: {device_full}  ·  Last action: {last_act}"
        )

        self._actions_wrap.setVisible(not is_host)
        if not is_host:
            self._role_combo.blockSignals(True)
            role_idx = self._role_combo.findData(role)
            if role_idx >= 0:
                self._role_combo.setCurrentIndex(role_idx)
            self._role_combo.blockSignals(False)
            self._populate_mute_combo(muted=is_muted, mute_rem=mute_rem)
            self._ban_btn.setText("Unban" if is_banned else "Ban")
            self._clear_paints_btn.setVisible(strokes > 0)
            self._clear_paints_btn.setText(f"Clear Paints ({strokes})")
            self._block_draw_btn.setText("Allow Drawing" if is_paint_blk else "Block Drawing")
            self._trust_btn.setEnabled(has_mac)
            self._trust_btn.setText("Untrust MAC" if is_trusted else "Trust MAC")
            self._transfer_btn.setVisible(not is_admin and not is_banned and role != "viewer")
            self._transfer_btn.setEnabled(is_online)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            if self._header_wrap.geometry().contains(pos):
                child = self.childAt(pos)
                if not isinstance(child, QtWidgets.QPushButton):
                    self.set_expanded(not self._expanded, emit=True)
        super().mouseReleaseEvent(event)


class ClientsTrustPage(QtWidgets.QWidget):
    """Manage LAN clients with inline expandable cards, sorting, filtering & Trusted MACs."""

    def __init__(
        self,
        backend_getter: Callable[[], CockpitBackend],
        motion: MotionConfig,
        tokens: ThemeTokens,
        task_runner: Any,
        notify: Callable[[str, str], None],
        on_state_mutated: Callable[[], None],
        parent: QtWidgets.QWidget | None = None,
        *,
        ui_profile: str = "simple",
    ) -> None:
        super().__init__(parent)
        self._get_backend = backend_getter
        self._motion = motion
        self._tokens = tokens
        self._runner = task_runner
        self._notify = notify
        self._on_mutated = on_state_mutated
        self._ui_profile = ui_profile if ui_profile in ("simple", "advanced") else "simple"
        self._all_muted = False
        self._active_filters: set[str] = {"all"}
        self._filter_buttons: dict[str, QtWidgets.QPushButton] = {}
        self._sort_by = "last_active"
        self._expanded_ips: set[str] = set()
        self._cards_by_ip: dict[str, ClientCardWidget] = {}
        self.client_cards: list[ClientCardWidget] = []
        self._grid_cols = 2
        self._last_trusted_sig: str = ""
        self._build_ui()
        self.set_ui_profile(self._ui_profile)

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 16)
        root.setSpacing(10)

        hdr = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("Clients", self)
        title.setObjectName("PageTitle")
        hdr.addWidget(title, 1)

        reset_admin_btn = QtWidgets.QPushButton("Reset Admin")
        reset_admin_btn.setObjectName("DangerBtn")
        reset_admin_btn.setMinimumHeight(34)
        reset_admin_btn.clicked.connect(self._reset_admin_claim)

        self.mute_all_btn = QtWidgets.QPushButton("Mute All")
        self.mute_all_btn.setObjectName("WarnBtn")
        self.mute_all_btn.setMinimumHeight(34)
        self.mute_all_btn.clicked.connect(lambda: self._mute_all(not self._all_muted))

        hdr.addWidget(reset_admin_btn)
        hdr.addWidget(self.mute_all_btn)
        root.addLayout(hdr)

        # Pending Admin Transfer banner
        self._transfer_bar = CardFrame("", parent=self)
        self._transfer_bar.setVisible(False)
        tb_row = QtWidgets.QHBoxLayout()
        self._transfer_lbl = QtWidgets.QLabel("", self._transfer_bar)
        self._transfer_cancel_btn = QtWidgets.QPushButton("Cancel Transfer", self._transfer_bar)
        self._transfer_cancel_btn.setObjectName("DangerBtn")
        self._transfer_cancel_btn.clicked.connect(self._cancel_transfer)
        tb_row.addWidget(self._transfer_lbl, 1)
        tb_row.addWidget(self._transfer_cancel_btn)
        self._transfer_bar.body_layout.addLayout(tb_row)
        root.addWidget(self._transfer_bar)

        # Toolbar: Search + Regular/Fuzzy + Sort
        toolbar = QtWidgets.QHBoxLayout()
        toolbar.setSpacing(8)
        self.search_edit = QtWidgets.QLineEdit(self)
        self.search_edit.setPlaceholderText("Search name, IP, hostname, MAC, vendor, or role…")
        self.search_edit.setMinimumWidth(180)
        self.search_edit.setMaximumWidth(420)
        attach_search_icon(self.search_edit, self._tokens)
        toolbar.addWidget(self.search_edit, 1)

        self.search_mode_seg = SegmentedControl(
            SEARCH_MODE_TOGGLE, self._motion, self._tokens, parent=self
        )
        self.search_mode_seg.set_current("regular", emit=False)
        self.search_mode_seg.selectionChanged.connect(self._on_search_mode_changed)
        toolbar.addWidget(self.search_mode_seg)

        sort_lbl = QtWidgets.QLabel("Sort:", self)
        sort_lbl.setObjectName("MutedLabel")
        toolbar.addWidget(sort_lbl)

        self.sort_combo = StyledComboBox(self, min_width=136, max_width=180)
        for key, label in SORT_CHOICES:
            self.sort_combo.addItem(label, key)
        self.sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        toolbar.addWidget(self.sort_combo)
        toolbar.addStretch(1)
        root.addLayout(toolbar)

        # Multi-select Filter Tag Chips
        chips_host = FlowContainer(h_spacing=6, v_spacing=6, parent=self)
        for key, label in CLIENT_FILTER_TAGS:
            chip = QtWidgets.QPushButton(label, chips_host)
            chip.setObjectName("FilterChip")
            chip.setCheckable(True)
            chip.setChecked(key == "all")
            chip.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _c=False, k=key: self._toggle_filter_tag(k))
            self._filter_buttons[key] = chip
            chips_host.add_widget(chip)
        self._apply_role_chip_styles()
        root.addWidget(chips_host)

        # Model + Proxy (kept for clean filtering & test compatibility)
        self.model = ClientsTableModel(self)
        self.proxy = ClientsFilterProxyModel(self)
        self.proxy.setSourceModel(self.model)
        self.search_edit.textChanged.connect(self._on_search_changed)

        # Main Cards Stack (scroll area + empty state)
        self.clients_stack = QtWidgets.QStackedWidget(self)
        self.clients_empty = EmptyStateWidget(
            "clients",
            "No devices connected yet",
            "Scan the QR code on Home with your phone or tablet to connect.",
            self._tokens,
            action_label="Copy Remote URL",
            on_action=self._copy_remote_url,
            parent=self.clients_stack,
        )
        self.cards_scroll = QtWidgets.QScrollArea(self.clients_stack)
        self.cards_scroll.setWidgetResizable(True)
        self.cards_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self._cards_body = QtWidgets.QWidget(self.cards_scroll)
        self._cards_outer_lay = QtWidgets.QVBoxLayout(self._cards_body)
        self._cards_outer_lay.setContentsMargins(0, 2, 4, 4)
        self._cards_outer_lay.setSpacing(8)
        self._cards_lay = QtWidgets.QVBoxLayout()
        self._cards_lay.setContentsMargins(0, 0, 0, 0)
        self._cards_lay.setSpacing(8)
        self._no_match_lbl = QtWidgets.QLabel(
            "No clients match the current search query or filter tags.", self._cards_body
        )
        self._no_match_lbl.setObjectName("MutedLabel")
        self._no_match_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._no_match_lbl.setContentsMargins(0, 24, 0, 24)
        self._no_match_lbl.setVisible(False)
        self._cards_outer_lay.addWidget(self._no_match_lbl)
        self._cards_outer_lay.addLayout(self._cards_lay)
        self._cards_outer_lay.addStretch(1)
        self.cards_scroll.setWidget(self._cards_body)

        self.clients_stack.addWidget(self.clients_empty)
        self.clients_stack.addWidget(self.cards_scroll)
        root.addWidget(self.clients_stack, 1)

        # Trusted MACs compact card at bottom (visible only in Advanced UI layout)
        trusted_card = CardFrame("Trusted MACs (Bypass Join Policy on Reconnect)", parent=self)
        self._trusted_card = trusted_card
        trusted_card.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Maximum,
        )
        t_row = QtWidgets.QHBoxLayout()
        t_row.setSpacing(8)
        self.connected_mac_combo = StyledComboBox(trusted_card, min_width=170, max_width=270)
        self.connected_mac_combo.addItem("Pick connected device…", "")
        self.connected_mac_combo.currentIndexChanged.connect(self._on_pick_connected_mac)

        self.manual_mac_edit = QtWidgets.QLineEdit(trusted_card)
        cap_field(self.manual_mac_edit, 185)
        self.manual_mac_edit.setPlaceholderText("aa:bb:cc:dd:ee:ff")
        self.mac_label_edit = QtWidgets.QLineEdit(trusted_card)
        cap_field(self.mac_label_edit, 160)
        self.mac_label_edit.setPlaceholderText("Label (optional)")
        add_trust_btn = QtWidgets.QPushButton("Trust MAC", trusted_card)
        add_trust_btn.setObjectName("PrimaryBtn")
        add_trust_btn.clicked.connect(self._trust_manual_mac)
        rm_trust_btn = QtWidgets.QPushButton("Untrust Selected", trusted_card)
        rm_trust_btn.setObjectName("DangerBtn")
        rm_trust_btn.clicked.connect(self._untrust_selected)

        t_row.addWidget(self.connected_mac_combo)
        t_row.addWidget(self.manual_mac_edit)
        t_row.addWidget(self.mac_label_edit)
        t_row.addWidget(add_trust_btn)
        t_row.addWidget(rm_trust_btn)
        t_row.addStretch(1)
        trusted_card.body_layout.addLayout(t_row)

        self.trusted_stack = QtWidgets.QStackedWidget(trusted_card)
        self.trusted_stack.setMaximumHeight(92)
        t_empty = QtWidgets.QLabel(
            "No trusted MACs saved yet. Pick a connected device or enter a MAC address above.",
            self.trusted_stack,
        )
        t_empty.setObjectName("MutedLabel")
        t_empty.setMaximumHeight(24)
        self.trusted_list = QtWidgets.QListWidget(self.trusted_stack)
        self.trusted_list.setMaximumHeight(88)
        self.trusted_stack.addWidget(t_empty)
        self.trusted_stack.addWidget(self.trusted_list)
        self.trusted_stack.setFixedHeight(28)
        trusted_card.body_layout.addWidget(self.trusted_stack)
        root.addWidget(trusted_card)

    def set_ui_profile(self, profile: str) -> None:
        """Show Trusted MACs management only in Advanced layout; keep Simple layout clean."""
        clean = profile if profile in ("simple", "advanced") else "simple"
        self._ui_profile = clean
        is_adv = clean == "advanced"
        self._trusted_card.setVisible(is_adv)
        trust_chip = self._filter_buttons.get("trusted")
        if trust_chip is not None:
            trust_chip.setVisible(is_adv)
            if not is_adv and "trusted" in self._active_filters:
                self._active_filters.discard("trusted")
                if not self._active_filters:
                    self._active_filters.add("all")
                for tag, btn in self._filter_buttons.items():
                    btn.setChecked(tag in self._active_filters)
                self.proxy.set_status_filters(self._active_filters)
                self._sync_client_cards()

    def _on_search_changed(self, text: str) -> None:
        self.proxy.set_search(text)
        self._sync_client_cards()

    def _on_search_mode_changed(self, mode: str) -> None:
        self.proxy.set_fuzzy(normalize_search_mode(mode) == "fuzzy")
        self._sync_client_cards()

    def _on_sort_changed(self, _idx: int) -> None:
        self._sort_by = str(self.sort_combo.currentData() or "last_active")
        self._sync_client_cards()

    def set_default_search_mode(self, mode: str) -> None:
        norm = normalize_search_mode(mode)
        self.search_mode_seg.set_current(norm, emit=False)
        self.proxy.set_fuzzy(norm == "fuzzy")
        self._sync_client_cards()

    def toggle_filter_tag(self, key: str) -> None:
        self._toggle_filter_tag(key)

    def _toggle_filter_tag(self, key: str) -> None:
        if key == "all":
            self._active_filters = {"all"}
        else:
            self._active_filters.discard("all")
            if key in self._active_filters:
                self._active_filters.discard(key)
            else:
                opp = _EXCLUSIVE_PAIRS.get(key)
                if opp:
                    self._active_filters.discard(opp)
                self._active_filters.add(key)
            if not self._active_filters:
                self._active_filters = {"all"}
        for tag, btn in self._filter_buttons.items():
            btn.setChecked(tag in self._active_filters)
        self.proxy.set_status_filters(self._active_filters)
        self._sync_client_cards()

    def set_layout_mode(self, mode: str) -> None:
        self._grid_cols = 1
        _ = mode

    def _apply_role_chip_styles(self) -> None:
        """Apply matching role border & active tint styles to role filter tag chips."""
        tk = self._tokens
        bw = tk.border_width
        for role_key in ("admin", "moderator", "presenter", "viewer"):
            btn = self._filter_buttons.get(role_key)
            if btn is None:
                continue
            _tone, border_hex, soft_bg, text_hex = role_visual_spec(role_key, tk)
            bd = parse_qcolor(border_hex, QtGui)
            rest_bd = f"rgba({bd.red()}, {bd.green()}, {bd.blue()}, {0.48 if tk.is_dark else 0.42})"
            hover_bd = f"rgba({bd.red()}, {bd.green()}, {bd.blue()}, 0.85)"
            btn.setStyleSheet(
                f"QPushButton#FilterChip {{ border: {bw}px solid {rest_bd}; color: {text_hex}; }}"
                f"QPushButton#FilterChip:hover {{ border-color: {hover_bd}; background: {soft_bg}; }}"
                f"QPushButton#FilterChip:checked {{ background: {soft_bg}; border-color: {border_hex}; color: {text_hex}; }}"
            )

    def focus_search(self) -> None:
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        update_search_icon_theme(self.search_edit, tokens)
        self.search_mode_seg.set_theme(tokens)
        self.clients_empty.set_theme(tokens)
        self._apply_role_chip_styles()
        for card in self._cards_by_ip.values():
            card.set_theme(tokens)

    def _copy_remote_url(self) -> None:
        url = self._get_backend().remote_url
        if url:
            QtWidgets.QApplication.clipboard().setText(url)
            self._notify("Copied Remote URL to clipboard.", "ok")

    def _sort_clients(self, clients: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if self._sort_by == "requests":
            return sorted(
                clients,
                key=lambda c: (-int(c.get("requests") or 0), not bool(c.get("online"))),
            )
        if self._sort_by == "rate":
            return sorted(
                clients,
                key=lambda c: (-_client_rate(c), not bool(c.get("online"))),
            )
        if self._sort_by == "name":
            return sorted(
                clients,
                key=lambda c: str(c.get("display_name") or c.get("ip") or "").lower(),
            )
        if self._sort_by == "role":
            return sorted(
                clients,
                key=lambda c: (
                    _ROLE_ORDER.get(str(c.get("role") or "presenter").lower(), 5),
                    not bool(c.get("online")),
                ),
            )
        return sorted(
            clients,
            key=lambda c: (not bool(c.get("online")), float(c.get("last_seen_ago_s") or 0.0)),
        )

    def refresh(self, snapshot: dict[str, Any]) -> None:
        self._all_muted = bool(snapshot.get("clients_muted"))
        self.mute_all_btn.setText("Unmute All" if self._all_muted else "Mute All")
        self.mute_all_btn.setObjectName("PrimaryBtn" if self._all_muted else "WarnBtn")
        self.mute_all_btn.style().unpolish(self.mute_all_btn)
        self.mute_all_btn.style().polish(self.mute_all_btn)

        pend = snapshot.get("pending_transfer")
        if isinstance(pend, dict) and pend.get("target_ip"):
            self._transfer_lbl.setText(
                f"Pending Admin transfer to {pend['target_ip']} ({pend.get('expires_in_s', 0)}s remaining)…"
            )
            self._transfer_bar.setVisible(True)
        else:
            self._transfer_bar.setVisible(False)

        clients = [c for c in (snapshot.get("clients") or []) if isinstance(c, dict)]
        self.model.set_clients(clients)
        self._sync_client_cards()

        # Connected device picker (only update if options changed)
        prev_pick = self.connected_mac_combo.currentData()
        self.connected_mac_combo.blockSignals(True)
        self.connected_mac_combo.clear()
        self.connected_mac_combo.addItem("Pick connected device…", "")
        for c in clients:
            mac = str(c.get("mac") or "").strip()
            if mac and mac.lower() != "unavailable":
                name = str(c.get("display_name") or c.get("ip") or "")
                vendor = _client_vendor(c)
                lbl = f"{name} · {mac}" + (f" ({vendor})" if vendor else "")
                self.connected_mac_combo.addItem(lbl, mac)
        if prev_pick:
            idx = self.connected_mac_combo.findData(prev_pick)
            if idx >= 0:
                self.connected_mac_combo.setCurrentIndex(idx)
        self.connected_mac_combo.blockSignals(False)

        trusted = snapshot.get("trusted_devices") or snapshot.get("trusted_macs") or []
        t_sig = repr(trusted)
        if t_sig != self._last_trusted_sig:
            self._last_trusted_sig = t_sig
            self.trusted_list.clear()
            for item in trusted:
                if isinstance(item, dict):
                    mac = str(item.get("mac") or "")
                    lbl = str(item.get("label") or "")
                    txt = f"{mac} — {lbl}" if lbl else mac
                else:
                    mac = str(item)
                    txt = mac
                lw_item = QtWidgets.QListWidgetItem(txt)
                lw_item.setData(QtCore.Qt.ItemDataRole.UserRole, mac)
                self.trusted_list.addItem(lw_item)
            self.trusted_stack.setCurrentIndex(1 if trusted else 0)
            self.trusted_stack.setFixedHeight(88 if trusted else 28)

    def _sync_client_cards(self) -> None:
        """Update existing ClientCardWidgets in-place by IP to eliminate hover/focus glitches."""
        total_clients = self.model.rowCount()
        if total_clients <= 0:
            for card in self._cards_by_ip.values():
                card.setVisible(False)
            self.client_cards.clear()
            self._no_match_lbl.setVisible(False)
            self.clients_stack.setCurrentWidget(self.clients_empty)
            return

        visible_clients: list[dict[str, Any]] = []
        for row in range(self.proxy.rowCount()):
            src = self.proxy.mapToSource(self.proxy.index(row, 0))
            client = self.model.client_at(src.row())
            if client is not None:
                visible_clients.append(client)

        ordered = self._sort_clients(visible_clients)
        visible_ips = {str(c.get("ip") or "") for c in ordered}

        # Remove cards whose IP disappeared from the full model
        all_ips = {
            str((self.model.client_at(r) or {}).get("ip") or "") for r in range(self.model.rowCount())
        }
        for stale_ip in [ip for ip in self._cards_by_ip if ip not in all_ips]:
            stale_card = self._cards_by_ip.pop(stale_ip)
            self._cards_lay.removeWidget(stale_card)
            stale_card.hide()
            stale_card.deleteLater()
            self._expanded_ips.discard(stale_ip)

        # Hide filtered-out cards without destroying them
        for ip, card in self._cards_by_ip.items():
            if ip not in visible_ips:
                card.setVisible(False)

        self._no_match_lbl.setVisible(len(ordered) == 0)
        new_cards_list: list[ClientCardWidget] = []
        for pos, client in enumerate(ordered):
            ip = str(client.get("ip") or "")
            existing = self._cards_by_ip.get(ip)
            if existing is None:
                card = ClientCardWidget(
                    client,
                    self._tokens,
                    self._motion,
                    expanded=(ip in self._expanded_ips),
                    parent=self._cards_body,
                )
                card.toggledExpand.connect(self._on_card_expand_toggled)
                card.roleChanged.connect(self._apply_role)
                card.muteRequested.connect(self._toggle_mute)
                card.kickRequested.connect(self._kick_client)
                card.banRequested.connect(self._toggle_ban)
                card.clearPaintsRequested.connect(self._clear_client_paints)
                card.paintBlockRequested.connect(self._toggle_paint_block)
                card.trustRequested.connect(self._set_mac_trust)
                card.transferRequested.connect(self._transfer_admin)
                self._cards_by_ip[ip] = card
            else:
                card = existing
                card.update_client(client, self._tokens)
            self._cards_lay.insertWidget(pos, card)
            card.setVisible(True)
            new_cards_list.append(card)

        self.client_cards = new_cards_list
        self.clients_stack.setCurrentWidget(self.cards_scroll)

    def _on_card_expand_toggled(self, ip: str, expanded: bool) -> None:
        if expanded:
            self._expanded_ips.add(ip)
        else:
            self._expanded_ips.discard(ip)

    def _on_pick_connected_mac(self, index: int) -> None:
        mac = str(self.connected_mac_combo.itemData(index) or "")
        if mac:
            self.manual_mac_edit.setText(mac)

    def _mute_all(self, muted: bool) -> None:
        self._runner.submit(
            lambda: self._get_backend().mute_all(muted),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify("Muted all clients." if muted else "Unmuted all clients.", "info"),
            ),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _apply_role(self, ip: str, role: str) -> None:
        self._runner.submit(
            lambda: self._get_backend().set_client_role(ip, role),
            on_done=lambda _r: (self._on_mutated(), self._notify(f"Set {ip} role to {role}.", "ok")),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _toggle_mute(self, ip: str, duration_s: Any) -> None:
        card = self._cards_by_ip.get(ip)
        cur_muted = bool(card._client.get("muted")) if card is not None else False
        want = True if duration_s is not None else (not cur_muted)
        self._runner.submit(
            lambda: self._get_backend().mute_client(ip, want, duration_s=duration_s),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify(f"{'Muted' if want else 'Unmuted'} {ip}.", "info"),
            ),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _kick_client(self, ip: str) -> None:
        if not confirm_danger(
            self,
            "Kick Client?",
            f"Disconnect {ip} and revoke its session cookie?",
            confirm_label="Kick",
        ):
            return
        self._runner.submit(
            lambda: self._get_backend().kick_client(ip),
            on_done=lambda _r: (self._on_mutated(), self._notify(f"Kicked {ip}.", "warn")),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _toggle_ban(self, ip: str, want: bool) -> None:
        if want and not confirm_danger(
            self, "Ban Client?", f"Immediately block {ip} from this session?", confirm_label="Ban"
        ):
            return
        self._runner.submit(
            lambda: self._get_backend().ban_client(ip, want),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify(f"{'Banned' if want else 'Unbanned'} {ip}.", "warn"),
            ),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _clear_client_paints(self, ip: str) -> None:
        self._runner.submit(
            lambda: self._get_backend().clear_client_paints(ip),
            on_done=lambda n: (
                self._on_mutated(),
                self._notify(f"Removed {n} stroke(s) from {ip}.", "ok"),
            ),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _toggle_paint_block(self, ip: str, blocked: bool) -> None:
        self._runner.submit(
            lambda: self._get_backend().set_client_paint_blocked(ip, blocked),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify(f"{'Blocked' if blocked else 'Allowed'} slide drawing for {ip}.", "info"),
            ),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _set_mac_trust(self, mac: str, label: str, want_trust: bool) -> None:
        fn = (
            (lambda: self._get_backend().trust_mac(mac, label=label))
            if want_trust
            else (lambda: self._get_backend().untrust_mac(mac))
        )
        self._runner.submit(
            fn,
            on_done=lambda _r: (self._on_mutated(), self._notify(f"Updated trust for {mac}.", "ok")),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _transfer_admin(self, ip: str) -> None:
        self._runner.submit(
            lambda: self._get_backend().transfer_admin(ip),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify(f"Admin transfer sent to {ip}.", "ok"),
            ),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _cancel_transfer(self) -> None:
        backend = self._get_backend()
        cancel_fn = getattr(backend, "cancel_admin_transfer", None)
        if not callable(cancel_fn):
            return
        self._runner.submit(
            cancel_fn,
            on_done=lambda _r: (self._on_mutated(), self._notify("Admin transfer cancelled.", "info")),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _trust_manual_mac(self) -> None:
        mac = self.manual_mac_edit.text().strip()
        label = self.mac_label_edit.text().strip()
        if not mac:
            self._notify("Enter or pick a MAC address first.", "warn")
            return

        def _done(_r: Any) -> None:
            self.manual_mac_edit.clear()
            self.mac_label_edit.clear()
            self._on_mutated()
            self._notify(f"Trusted MAC {mac}.", "ok")

        self._runner.submit(
            lambda: self._get_backend().trust_mac(mac, label=label),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _untrust_selected(self) -> None:
        item = self.trusted_list.currentItem()
        if item is None:
            return
        mac = str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "")
        if not mac:
            return
        if not confirm_danger(
            self,
            "Remove Trusted MAC?",
            f"Remove {mac} from the persistent trusted devices store?",
            confirm_label="Remove",
        ):
            return
        self._runner.submit(
            lambda: self._get_backend().untrust_mac(mac),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify(f"Removed trusted MAC {mac}.", "info"),
            ),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _reset_admin_claim(self) -> None:
        if not confirm_danger(
            self,
            "Reset Claimed Admin?",
            "Clears the active Admin claim so the next Admin QR scan can claim Admin rights.",
            confirm_label="Reset Admin",
        ):
            return
        self._runner.submit(
            lambda: self._get_backend().reset_admin_claim(),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify("Admin claim reset. Next Admin QR scan can claim Admin.", "ok"),
            ),
            on_error=lambda e: self._notify(e, "err"),
        )
