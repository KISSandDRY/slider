"""Q&A Moderation Cards, User-Friendly Moderation Activity Feed & Scoped Report Exporter page."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from .._search import matches_query, normalize_search_mode
from .animations import AnimatedStackedWidget, MotionConfig
from .bridge import CockpitBackend
from .icons import get_icon, qt_text
from .theme import ThemeTokens, parse_qcolor
from .widgets import (
    CardFrame,
    EmptyStateWidget,
    FlowContainer,
    PillBadge,
    SegmentedControl,
    SegmentedTabsAdapter,
    StyledComboBox,
    ToggleSwitch,
    attach_search_icon,
    update_search_icon_theme,
)

_QA_SEARCH_MODES: tuple[tuple[str, str], ...] = (
    ("regular", "Regular"),
    ("fuzzy", "Fuzzy"),
)

_QA_FILTER_CHIPS: tuple[tuple[str, str], ...] = (
    ("all", "All"),
    ("pending", "Pending"),
    ("approved", "Approved"),
    ("pinned", "Pinned"),
    ("answered", "Answered"),
    ("declined", "Declined"),
)

_MOD_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("all", "All"),
    ("clients", "Clients"),
    ("paint", "Paint"),
    ("qa", "Q&A"),
    ("security", "Security"),
)

# (friendly_label, tone, icon_name, category)
_MOD_ACTION_META: dict[str, tuple[str, str, str, str]] = {
    "mute": ("Muted", "warn", "mute", "clients"),
    "unmute": ("Unmuted", "ok", "audio", "clients"),
    "mute_all": ("Muted All", "warn", "mute", "clients"),
    "unmute_all": ("Unmuted All", "ok", "audio", "clients"),
    "ban": ("Banned", "err", "ban", "clients"),
    "unban": ("Unbanned", "ok", "check", "clients"),
    "kick": ("Kicked", "warn", "close", "clients"),
    "role_change": ("Role Changed", "accent", "clients", "clients"),
    "clear_paints": ("Paints Cleared", "purple", "eraser", "paint"),
    "delete_stroke": ("Stroke Removed", "purple", "eraser", "paint"),
    "paint_block": ("Drawing Blocked", "warn", "paint", "paint"),
    "paint_unblock": ("Drawing Allowed", "ok", "paint", "paint"),
    "panic_clear_overlay": ("Overlay Cleared", "err", "eraser", "paint"),
    "qa_approve": ("Q&A Approved", "ok", "check", "qa"),
    "qa_decline": ("Q&A Declined", "err", "close", "qa"),
    "qa_pin": ("Q&A Pinned", "accent", "pin", "qa"),
    "qa_unpin": ("Q&A Unpinned", "neutral", "pin", "qa"),
    "qa_answer": ("Q&A Answered", "info", "ok", "qa"),
    "qa_dismiss": ("Q&A Dismissed", "neutral", "trash", "qa"),
    "qa_merge": ("Q&A Merged", "info", "info", "qa"),
    "pin_enabled": ("Join PIN On", "accent", "lock", "security"),
    "pin_disabled": ("Join PIN Off", "neutral", "lock", "security"),
    "token_rotated": ("Link Rotated", "accent", "key", "security"),
}


def _format_mod_time(raw_ts: Any) -> str:
    txt = str(raw_ts or "").strip()
    if not txt:
        return "—"
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        local_dt = dt.astimezone()
        return local_dt.strftime("%H:%M:%S")
    except ValueError:
        return txt[-8:] if len(txt) >= 8 else txt


def _describe_mod_action(action: str) -> tuple[str, str, str, str]:
    key = (action or "").strip().lower()
    if key in _MOD_ACTION_META:
        return _MOD_ACTION_META[key]
    if key.startswith("qa_"):
        return (key.replace("_", " ").title(), "info", "help", "qa")
    if "paint" in key or "stroke" in key or "overlay" in key:
        return (key.replace("_", " ").title(), "purple", "paint", "paint")
    if "pin" in key or "token" in key:
        return (key.replace("_", " ").title(), "accent", "shield", "security")
    return (key.replace("_", " ").title() or "Event", "neutral", "shield", "clients")


def _format_mod_detail(detail: str) -> str:
    txt = (detail or "").strip()
    if not txt:
        return ""
    if txt.startswith("removed="):
        n = txt.split("=", 1)[1].strip()
        return f"Removed {n} stroke{'s' if n != '1' else ''}"
    if txt.startswith("duration="):
        raw = txt.split("=", 1)[1].rstrip("s").strip()
        try:
            sec = int(raw)
            if sec >= 60 and sec % 60 == 0:
                return f"For {sec // 60} min"
            return f"For {sec}s"
        except ValueError:
            return txt
    return txt


def _qa_status_spec(status: str, pinned: bool, tokens: ThemeTokens) -> tuple[str, str, str]:
    """Return ``(label, tone, border_hex)`` for a Q&A question card."""
    st = (status or "approved").strip().lower()
    if pinned and st not in ("answered", "declined"):
        return ("Pinned", "accent", tokens.accent_hover if tokens.is_dark else tokens.accent)
    if st == "pending":
        return ("Pending", "warn", tokens.warn)
    if st == "approved":
        return ("Approved", "ok", tokens.ok)
    if st == "answered":
        return ("Answered", "info", tokens.info)
    if st == "declined":
        return ("Declined", "err", tokens.err)
    return (st.capitalize(), "neutral", tokens.border_strong)


def _qa_effective_status(question: dict[str, Any]) -> str:
    """Resolve effective display status (honoring ``answered=True`` even when ``status=='approved'``)."""
    raw = str(question.get("status") or "approved").strip().lower()
    if raw == "declined":
        return "declined"
    if bool(question.get("answered")) or raw == "answered":
        return "answered"
    return raw or "approved"


def _qa_is_pinned(question: dict[str, Any]) -> bool:
    """Return True when a Q&A item is starred/pinned under either schema key."""
    return bool(question.get("starred") or question.get("pinned"))


class QaQuestionCard(QtWidgets.QFrame):
    """YouTube-comment-style Q&A moderation card with left borderless upvote, header Pin & action divider."""

    actionRequested = QtCore.Signal(str, str)  # (question_id, action)

    def __init__(
        self,
        question: dict[str, Any],
        tokens: ThemeTokens,
        motion: MotionConfig,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._q = dict(question)
        self._tokens = tokens
        self._motion = motion
        self._hover_t = 0.0
        self._last_sig: tuple[Any, ...] = ()
        self._border_hex = tokens.border
        self._is_pinned = False
        self._busy = False
        self.setObjectName("Card")
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Maximum)

        self._hover_anim = QtCore.QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(12, 12, 14, 12)
        outer.setSpacing(12)

        # Left end: borderless rounded upvote pill (priority metric scannable at a glance)
        self._vote_box = QtWidgets.QWidget(self)
        self._vote_box.setObjectName("QaVotePill")
        self._vote_box.setMinimumWidth(44)
        self._vote_box.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed
        )
        v_lay = QtWidgets.QVBoxLayout(self._vote_box)
        v_lay.setContentsMargins(8, 6, 8, 6)
        v_lay.setSpacing(2)
        self._vote_icon = QtWidgets.QLabel(self._vote_box)
        self._vote_icon.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._vote_lbl = QtWidgets.QLabel("0", self._vote_box)
        self._vote_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._vote_lbl.setObjectName("CardTitle")
        v_lay.addWidget(self._vote_icon)
        v_lay.addWidget(self._vote_lbl)
        outer.addWidget(self._vote_box, 0, QtCore.Qt.AlignmentFlag.AlignTop)

        # Main comment column: Header (avatar + author + chips + Pin) -> Message -> Divider -> Actions
        center = QtWidgets.QVBoxLayout()
        center.setContentsMargins(0, 0, 0, 0)
        center.setSpacing(0)

        meta_row = QtWidgets.QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(7)

        self._avatar_lbl = QtWidgets.QLabel("?", self)
        self._avatar_lbl.setFixedSize(26, 26)
        self._avatar_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

        self._author_lbl = QtWidgets.QLabel("Guest", self)
        self._author_lbl.setObjectName("CardTitle")
        self._author_badge = self._author_lbl  # compatibility alias
        self._meta_dot = QtWidgets.QLabel("·", self)
        self._meta_dot.setObjectName("MutedLabel")
        self._slide_badge = PillBadge("Slide 1", tokens, tone="info", parent=self)
        self._tag_badge = PillBadge("", tokens, tone="purple", parent=self)
        self._status_badge = PillBadge("Pending", tokens, tone="warn", parent=self)

        # Header-right utility slot: Pin / Unpin button
        self._btn_pin = QtWidgets.QPushButton("Pin", self)
        self._btn_pin.setObjectName("GhostBtn")
        self._btn_pin.setMinimumHeight(26)
        self._btn_pin.clicked.connect(
            lambda _c=False: self._emit("unstar" if self._is_pinned else "star")
        )

        meta_row.addWidget(self._avatar_lbl)
        meta_row.addWidget(self._author_lbl)
        meta_row.addWidget(self._meta_dot)
        meta_row.addWidget(self._slide_badge)
        meta_row.addWidget(self._tag_badge)
        meta_row.addWidget(self._status_badge)
        meta_row.addStretch(1)
        meta_row.addWidget(self._btn_pin)
        center.addLayout(meta_row)

        # Question message body
        center.addSpacing(8)
        self._text_lbl = QtWidgets.QLabel("", self)
        self._text_lbl.setWordWrap(True)
        self._text_lbl.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        center.addWidget(self._text_lbl)

        # Subtle hairline divider separating question body cleanly from action buttons
        center.addSpacing(10)
        self._action_divider = QtWidgets.QFrame(self)
        self._action_divider.setObjectName("QaActionDivider")
        self._action_divider.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        self._action_divider.setFixedHeight(1)
        center.addWidget(self._action_divider)

        center.addSpacing(9)
        act_row = QtWidgets.QHBoxLayout()
        act_row.setContentsMargins(0, 0, 0, 0)
        act_row.setSpacing(8)
        self._btn_approve = QtWidgets.QPushButton("Approve", self)
        self._btn_approve.setObjectName("PrimaryBtn")
        self._btn_approve.clicked.connect(lambda _c=False: self._emit("approve"))

        self._btn_decline = QtWidgets.QPushButton("Decline", self)
        self._btn_decline.setObjectName("DangerBtn")
        self._btn_decline.clicked.connect(lambda _c=False: self._emit("decline"))

        self._btn_answer = QtWidgets.QPushButton("Mark Answered", self)
        self._btn_answer.setObjectName("PrimaryBtn")
        self._btn_answer.clicked.connect(lambda _c=False: self._emit("answer"))

        self._btn_reopen = QtWidgets.QPushButton("Reopen", self)
        self._btn_reopen.setObjectName("ChipBtn")
        self._btn_reopen.clicked.connect(lambda _c=False: self._emit("reopen"))

        self._btn_dismiss = QtWidgets.QPushButton("Dismiss", self)
        self._btn_dismiss.setObjectName("GhostBtn")
        self._btn_dismiss.clicked.connect(lambda _c=False: self._emit("dismiss"))

        for btn in (
            self._btn_approve,
            self._btn_decline,
            self._btn_answer,
            self._btn_reopen,
            self._btn_dismiss,
        ):
            act_row.addWidget(btn)
        act_row.addStretch(1)
        center.addLayout(act_row)
        outer.addLayout(center, 1)

        self.update_question(question, tokens)

    def _get_hover(self) -> float:
        return self._hover_t

    def _set_hover(self, v: float) -> None:
        self._hover_t = max(0.0, min(1.0, float(v)))
        self.update()

    hoverProgress = QtCore.Property(float, _get_hover, _set_hover)

    @property
    def question_id(self) -> str:
        return str(self._q.get("id") or "")

    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        for btn in (
            self._btn_pin,
            self._btn_approve,
            self._btn_decline,
            self._btn_answer,
            self._btn_reopen,
            self._btn_dismiss,
        ):
            btn.setEnabled(not self._busy)

    def _emit(self, action: str) -> None:
        qid = self.question_id
        if qid and not self._busy:
            self.set_busy(True)
            self.actionRequested.emit(qid, action)

    def _animate_hover(self, entering: bool) -> None:
        target = 1.0 if entering else 0.0
        dur = self._motion.duration(130 if entering else 160)
        self._hover_anim.stop()
        if dur <= 0:
            self._hover_t = target
            self.update()
            return
        self._hover_anim.setDuration(dur)
        self._hover_anim.setStartValue(self._hover_t)
        self._hover_anim.setEndValue(target)
        self._hover_anim.start()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._animate_hover(True)
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._animate_hover(False)
        super().leaveEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        base = parse_qcolor(self._border_hex, QtGui)
        rect = QtCore.QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        if self._hover_t > 0.01:
            fill = QtGui.QColor(base)
            fill.setAlpha(round((18 if self._tokens.is_dark else 12) * self._hover_t))
            p.setBrush(fill)
        else:
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        rest_a = 95 if self._tokens.is_dark else 85
        bd = QtGui.QColor(base)
        bd.setAlpha(min(255, rest_a + round((220 - rest_a) * self._hover_t)))
        p.setPen(QtGui.QPen(bd, 1.2 + 0.35 * self._hover_t))
        p.drawRoundedRect(rect, 12.0, 12.0)
        p.end()

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._last_sig = ()
        self.update_question(self._q, tokens)

    def update_question(self, question: dict[str, Any], tokens: ThemeTokens | None = None) -> None:
        if tokens is not None:
            self._tokens = tokens
        self._q = dict(question)
        self.set_busy(False)
        tk = self._tokens
        status = _qa_effective_status(question)
        pinned = _qa_is_pinned(question)
        self._is_pinned = pinned
        votes = int(question.get("upvotes", question.get("votes", 0)) or 0)
        author = str(question.get("author") or "Anonymous").strip()
        tags = [str(t).strip() for t in (question.get("tags") or []) if str(t).strip()]
        if not tags and question.get("tag"):
            tags = [str(question["tag"]).strip()]
        tag_str = ", ".join(tags)
        slide_val = question.get("slide_num") or question.get("slide")
        text = str(question.get("text") or "").strip()

        sig = (status, pinned, votes, author, tag_str, slide_val, text, tk.name)
        if sig == self._last_sig:
            return
        self._last_sig = sig

        lbl, tone, border_hex = _qa_status_spec(status, pinned, tk)
        self._border_hex = border_hex

        initial = (author[:1] or "?").upper()
        self._avatar_lbl.setText(initial)
        self._avatar_lbl.setStyleSheet(
            f"background: {tk.accent_soft if pinned else tk.surface_2};"
            f"color: {tk.accent_text if pinned else tk.text};"
            f"border: 1px solid {tk.accent_border if pinned else tk.border};"
            f"border-radius: 13px;"
            f"font-weight: 700;"
            f"font-size: 12px;"
        )

        # Borderless rounded upvote pill on the LEFT end of the card
        self._vote_lbl.setText(str(votes))
        highlighted_vote = pinned or votes >= 2
        vote_fg = tk.accent_text if highlighted_vote else tk.muted
        vote_bg = tk.accent_soft if highlighted_vote else tk.surface_2
        self._vote_icon.setPixmap(get_icon("upvote", color=vote_fg).pixmap(14, 14))
        self._vote_lbl.setStyleSheet(
            f"color: {vote_fg}; background: transparent; border: none; font-weight: 700; font-size: 14px;"
        )
        self._vote_icon.setStyleSheet("background: transparent; border: none;")
        self._vote_box.setStyleSheet(
            f"QWidget#QaVotePill {{ background: {vote_bg}; border: none; border-radius: 10px; }}"
        )

        self._text_lbl.setText(text)
        self._text_lbl.setStyleSheet(
            f"color: {tk.text}; font-size: 15px; line-height: 1.45; background: transparent;"
        )
        self._action_divider.setStyleSheet(
            f"QFrame#QaActionDivider {{ background: {tk.border}; border: none; }}"
        )
        self._status_badge.setText(lbl)
        self._status_badge.apply_tone(tone, tk)
        self._author_lbl.setText(author)

        has_slide = slide_val is not None and str(slide_val).strip() not in ("", "-", "0")
        self._slide_badge.setVisible(has_slide)
        self._meta_dot.setVisible(has_slide or bool(tag_str))
        if has_slide:
            self._slide_badge.setText(f"Slide {slide_val}")
            self._slide_badge.apply_tone("info", tk)

        self._tag_badge.setVisible(bool(tag_str))
        if tag_str:
            self._tag_badge.setText(f"#{tag_str}")
            self._tag_badge.apply_tone("purple", tk)

        # Contextual actions tailored to current question state (Pin stays cleanly in header slot)
        is_pending = status == "pending"
        is_answered = status == "answered"
        is_declined = status == "declined"
        self._btn_approve.setVisible(is_pending or is_declined)
        self._btn_decline.setVisible(is_pending)
        self._btn_pin.setVisible(not is_pending and not is_answered and not is_declined)
        self._btn_pin.setText("Unpin" if pinned else "Pin")
        self._btn_pin.setObjectName("ChipBtn" if pinned else "GhostBtn")
        self._btn_pin.style().unpolish(self._btn_pin)
        self._btn_pin.style().polish(self._btn_pin)
        self._btn_answer.setVisible(not is_pending and not is_answered and not is_declined)
        self._btn_reopen.setVisible(is_answered)
        self._btn_dismiss.setVisible(True)

        self._btn_approve.setIcon(get_icon("check", color=tk.text_on_accent))
        self._btn_decline.setIcon(get_icon("close", color=tk.err_text))
        self._btn_pin.setIcon(get_icon("pin", color=tk.accent_text if pinned else tk.muted))
        self._btn_answer.setIcon(get_icon("ok", color=tk.text_on_accent))
        self._btn_reopen.setIcon(get_icon("refresh", color=tk.text))
        self._btn_dismiss.setIcon(get_icon("trash", color=tk.muted))
        self.update()


class ModerationEventCard(QtWidgets.QFrame):
    """Compact, human-readable activity row for the Moderation feed."""

    def __init__(
        self,
        event: dict[str, Any],
        tokens: ThemeTokens,
        motion: MotionConfig,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._motion = motion
        self._hover_t = 0.0
        self.setObjectName("Card")
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Maximum)
        self._hover_anim = QtCore.QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(10)

        ts_txt = _format_mod_time(event.get("ts") or event.get("time") or event.get("timestamp"))
        action_raw = str(event.get("action") or "")
        label, tone, icon_name, _cat = _describe_mod_action(action_raw)
        target_name = str(event.get("target_name") or "").strip()
        target_ip = str(event.get("target_ip") or event.get("target") or "").strip()
        if target_name and target_ip and target_name.lower() != target_ip.lower():
            target_str = f"{target_name} ({target_ip})"
        else:
            target_str = target_name or target_ip or "Session"
        detail_str = _format_mod_detail(str(event.get("detail") or event.get("reason") or ""))

        self._time_lbl = QtWidgets.QLabel(ts_txt, self)
        self._time_lbl.setObjectName("MonoLabel")
        self._time_lbl.setFixedWidth(68)

        self._icon_lbl = QtWidgets.QLabel(self)
        self._icon_lbl.setFixedSize(18, 18)
        self._icon_name = icon_name
        self._tone = tone

        self._badge = PillBadge(label, tokens, tone=tone, parent=self)

        self._target_lbl = QtWidgets.QLabel(target_str, self)
        self._target_lbl.setObjectName("CardTitle")

        self._detail_lbl = QtWidgets.QLabel(detail_str, self)
        self._detail_lbl.setObjectName("MutedLabel")
        self._detail_lbl.setVisible(bool(detail_str))

        lay.addWidget(self._time_lbl)
        lay.addWidget(self._icon_lbl)
        lay.addWidget(self._badge)
        lay.addWidget(self._target_lbl)
        if detail_str:
            lay.addWidget(self._detail_lbl, 1)
        else:
            lay.addStretch(1)

        self._apply_icon_color()

    def _get_hover(self) -> float:
        return self._hover_t

    def _set_hover(self, v: float) -> None:
        self._hover_t = max(0.0, min(1.0, float(v)))
        self.update()

    hoverProgress = QtCore.Property(float, _get_hover, _set_hover)

    def _apply_icon_color(self) -> None:
        tk = self._tokens
        tone_colors = {
            "ok": tk.ok_text,
            "warn": tk.warn_text,
            "err": tk.err_text,
            "info": tk.info_text,
            "accent": tk.accent_text,
            "purple": "#d8b4fe" if tk.is_dark else "#6b21a8",
            "neutral": tk.muted,
        }
        col = tone_colors.get(self._tone, tk.muted)
        self._icon_lbl.setPixmap(get_icon(self._icon_name, color=col).pixmap(16, 16))

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._badge.set_theme(tokens)
        self._apply_icon_color()
        self.update()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        dur = self._motion.duration(120)
        self._hover_anim.stop()
        if dur <= 0:
            self._hover_t = 1.0
            self.update()
        else:
            self._hover_anim.setDuration(dur)
            self._hover_anim.setStartValue(self._hover_t)
            self._hover_anim.setEndValue(1.0)
            self._hover_anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        dur = self._motion.duration(150)
        self._hover_anim.stop()
        if dur <= 0:
            self._hover_t = 0.0
            self.update()
        else:
            self._hover_anim.setDuration(dur)
            self._hover_anim.setStartValue(self._hover_t)
            self._hover_anim.setEndValue(0.0)
            self._hover_anim.start()
        super().leaveEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        if self._hover_t <= 0.01:
            return
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        bd = parse_qcolor(self._tokens.accent_border, QtGui)
        bd.setAlpha(round(160 * self._hover_t))
        p.setPen(QtGui.QPen(bd, 1.1))
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(0.6, 0.6, -0.6, -0.6), 12.0, 12.0)
        p.end()


class ReportsQaPage(QtWidgets.QWidget):
    """Unified Stage workbench: Stage & Pacing, Live Q&A cards, Moderation feed & Report exporter."""

    def __init__(
        self,
        backend_getter: Callable[[], CockpitBackend],
        tokens: ThemeTokens,
        task_runner: Any,
        notify: Callable[[str, str], None],
        on_state_mutated: Callable[[], None],
        parent: QtWidgets.QWidget | None = None,
        *,
        motion: MotionConfig | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_backend = backend_getter
        self._tokens = tokens
        self._runner = task_runner
        self._notify = notify
        self._on_mutated = on_state_mutated
        self._motion = motion or MotionConfig()

        self._qa_enabled = False
        self._qa_filter = "all"
        self._qa_filter_btns: dict[str, QtWidgets.QPushButton] = {}
        self._qa_cards_by_id: dict[str, QaQuestionCard] = {}
        self.qa_cards: list[QaQuestionCard] = []
        self._last_qa_items: list[dict[str, Any]] = []

        self._mod_category = "all"
        self._mod_filter_btns: dict[str, QtWidgets.QPushButton] = {}
        self.mod_cards: list[ModerationEventCard] = []
        self._last_mod_events: list[dict[str, Any]] = []
        self._last_mod_sig: tuple[Any, ...] = ()

        self._build_ui()

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 16)
        root.setSpacing(12)

        title = QtWidgets.QLabel("Stage", self)
        title.setObjectName("PageTitle")
        root.addWidget(title)

        self._tab_keys: list[str] = ["qa", "moderation", "reports"]
        self._tab_labels: list[str] = [
            qt_text("Live Q&A"),
            "Moderation",
            "Reports",
        ]
        self._seg_host = QtWidgets.QHBoxLayout()
        self._seg_host.setContentsMargins(0, 0, 0, 0)
        root.addLayout(self._seg_host)

        self._pages_stack = AnimatedStackedWidget(self._motion, self)
        self._pages_stack.addWidget(self._build_qa_tab())
        self._pages_stack.addWidget(self._build_moderation_tab())
        self._pages_stack.addWidget(self._build_exporter_tab())
        root.addWidget(self._pages_stack, 1)

        self._rebuild_tab_bar(active_idx=0)

    def _rebuild_tab_bar(self, *, active_idx: int = 0) -> None:
        while self._seg_host.count():
            item = self._seg_host.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        items = list(zip(self._tab_keys, self._tab_labels, strict=True))
        self.stage_seg = SegmentedControl(items, self._motion, self._tokens, self, fit_content=True)
        self.stage_seg.selectionChanged.connect(self._on_stage_tab_selected)
        self._seg_host.addWidget(self.stage_seg, 0)
        self._seg_host.addStretch(1)
        self.tabs = SegmentedTabsAdapter(
            self.stage_seg, self._pages_stack, self._tab_keys, self._tab_labels
        )
        if 0 <= active_idx < len(self._tab_keys):
            self.stage_seg.set_current(self._tab_keys[active_idx], emit=False)
            self._pages_stack.setCurrentIndex(active_idx)

    def _on_stage_tab_selected(self, key: str) -> None:
        if key in self._tab_keys:
            self._pages_stack.setCurrentIndexAnimated(self._tab_keys.index(key))

    def attach_stage_tab(self, stage_widget: QtWidgets.QWidget) -> None:
        """Embed Rehearsal analytics player as the leading tab (legacy single-tab helper)."""
        self._tab_keys.insert(0, "rehearsal")
        self._tab_labels.insert(0, "Rehearsal")
        self._pages_stack.insertWidget(0, stage_widget)
        self._rebuild_tab_bar(active_idx=0)

    def attach_live_and_rehearsal_tabs(
        self, live_widget: QtWidgets.QWidget, rehearsal_widget: QtWidgets.QWidget
    ) -> None:
        """Embed dedicated Live preview/moderation (Tab 0) and Rehearsal player (Tab 1) in Stage."""
        self._tab_keys = ["live", "rehearsal", *self._tab_keys]
        self._tab_labels = ["Live", "Rehearsal", *self._tab_labels]
        self._pages_stack.insertWidget(0, rehearsal_widget)
        self._pages_stack.insertWidget(0, live_widget)
        self._rebuild_tab_bar(active_idx=0)

    def select_tab(self, key: str) -> None:
        if key in self._tab_keys:
            idx = self._tab_keys.index(key)
            self.stage_seg.set_current(key, emit=False)
            self._pages_stack.setCurrentIndexAnimated(idx)

    def detach_moderation_tab(self) -> QtWidgets.QWidget | None:
        """Extract the Moderation feed widget so Dev Workbench can host it as 'Moderation Log'."""
        if "moderation" not in self._tab_keys:
            return None
        idx = self._tab_keys.index("moderation")
        mod_w = self._pages_stack.widget(idx)
        if mod_w is None:
            return None
        self._pages_stack.removeWidget(mod_w)
        self._tab_keys.pop(idx)
        self._tab_labels.pop(idx)
        self._rebuild_tab_bar(active_idx=0)
        return mod_w

    def focus_moderation_search(self) -> bool:
        self.mod_search_edit.setFocus(QtCore.Qt.FocusReason.ShortcutFocusReason)
        self.mod_search_edit.selectAll()
        return True

    def refresh_moderation(self, snapshot: dict[str, Any]) -> None:
        """Update the Moderation Log cards even when embedded inside Dev Workbench."""
        events = [e for e in (snapshot.get("moderation_events") or []) if isinstance(e, dict)]
        self._last_mod_events = events
        self._rebuild_mod_cards(force=False)

    def _build_qa_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.setSpacing(10)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(10)
        self.qa_search_edit = QtWidgets.QLineEdit(w)
        self.qa_search_edit.setPlaceholderText("Search Q&A… (Ctrl+F)")
        self.qa_search_edit.setMinimumWidth(220)
        self.qa_search_edit.setMaximumWidth(320)
        attach_search_icon(self.qa_search_edit, self._tokens)
        self.qa_search_edit.textChanged.connect(lambda _t: self._sync_qa_cards())

        self.qa_search_mode_seg = SegmentedControl(
            _QA_SEARCH_MODES,
            self._motion,
            self._tokens,
            w,
            compact=True,
        )
        self.qa_search_mode_seg.setToolTip(
            "Switch between exact substring and FZF-style fuzzy Q&A search"
        )
        self.qa_search_mode_seg.selectionChanged.connect(lambda _k: self._sync_qa_cards())

        self.qa_summary = QtWidgets.QLabel("Q&A Disabled · 0 questions", w)
        self.qa_summary.setObjectName("MutedLabel")

        self.qa_toggle_btn = QtWidgets.QPushButton(qt_text("Disable Q&A"), w)
        self.qa_toggle_btn.setObjectName("ChipBtn")
        self.qa_toggle_btn.setVisible(False)
        self.qa_toggle_btn.clicked.connect(self._toggle_qa_enabled)

        top.addWidget(self.qa_search_edit)
        top.addWidget(self.qa_search_mode_seg)
        top.addWidget(self.qa_summary)
        top.addStretch(1)
        top.addWidget(self.qa_toggle_btn)
        lay.addLayout(top)

        chips_host = FlowContainer(h_spacing=6, v_spacing=6, parent=w)
        for key, label in _QA_FILTER_CHIPS:
            chip = QtWidgets.QPushButton(qt_text(label), chips_host)
            chip.setObjectName("FilterChip")
            chip.setCheckable(True)
            chip.setChecked(key == "all")
            chip.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _c=False, k=key: self._set_qa_filter(k))
            self._qa_filter_btns[key] = chip
            chips_host.add_widget(chip)
        lay.addWidget(chips_host)

        self.qa_stack = QtWidgets.QStackedWidget(w)
        self.qa_empty = EmptyStateWidget(
            "help",
            "No Audience Questions Yet",
            "Enable Live Audience Q&A to let audience phones (even muted viewers) submit and upvote questions.",
            self._tokens,
            action_label="Enable Live Q&A",
            on_action=self._enable_qa_quick,
            parent=self.qa_stack,
        )

        self.qa_scroll = QtWidgets.QScrollArea(self.qa_stack)
        self.qa_scroll.setWidgetResizable(True)
        self.qa_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self._qa_body = QtWidgets.QWidget(self.qa_scroll)
        qa_outer = QtWidgets.QVBoxLayout(self._qa_body)
        qa_outer.setContentsMargins(0, 2, 4, 4)
        qa_outer.setSpacing(8)
        self._qa_no_match = QtWidgets.QLabel("No questions match the current filter.", self._qa_body)
        self._qa_no_match.setObjectName("MutedLabel")
        self._qa_no_match.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._qa_no_match.setContentsMargins(0, 24, 0, 24)
        self._qa_no_match.setVisible(False)
        self._qa_cards_lay = QtWidgets.QVBoxLayout()
        self._qa_cards_lay.setContentsMargins(0, 0, 0, 0)
        self._qa_cards_lay.setSpacing(8)
        qa_outer.addWidget(self._qa_no_match)
        qa_outer.addLayout(self._qa_cards_lay)
        qa_outer.addStretch(1)
        self.qa_scroll.setWidget(self._qa_body)

        self.qa_stack.addWidget(self.qa_empty)
        self.qa_stack.addWidget(self.qa_scroll)
        lay.addWidget(self.qa_stack, 1)
        return w

    def _build_moderation_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.setSpacing(10)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(10)
        self.mod_search_edit = QtWidgets.QLineEdit(w)
        self.mod_search_edit.setPlaceholderText("Filter events… (Ctrl+F)")
        self.mod_search_edit.setMinimumWidth(220)
        self.mod_search_edit.setMaximumWidth(320)
        attach_search_icon(self.mod_search_edit, self._tokens)
        self.mod_search_edit.textChanged.connect(lambda _t: self._rebuild_mod_cards(force=True))

        chips_host = FlowContainer(h_spacing=6, v_spacing=6, parent=w)
        for key, label in _MOD_CATEGORIES:
            chip = QtWidgets.QPushButton(qt_text(label), chips_host)
            chip.setObjectName("FilterChip")
            chip.setCheckable(True)
            chip.setChecked(key == "all")
            chip.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _c=False, k=key: self._set_mod_category(k))
            self._mod_filter_btns[key] = chip
            chips_host.add_widget(chip)

        self.mod_count_lbl = QtWidgets.QLabel("0 events", w)
        self.mod_count_lbl.setObjectName("MutedLabel")

        top.addWidget(self.mod_search_edit)
        top.addWidget(chips_host, 1)
        top.addWidget(self.mod_count_lbl)
        lay.addLayout(top)

        self.mod_stack = QtWidgets.QStackedWidget(w)
        self.mod_empty = EmptyStateWidget(
            "shield",
            "No Moderation Events Recorded",
            "Client mutes, bans, role changes, paint wipes, and Q&A triage actions appear here automatically.",
            self._tokens,
            parent=self.mod_stack,
        )

        self.mod_scroll = QtWidgets.QScrollArea(self.mod_stack)
        self.mod_scroll.setWidgetResizable(True)
        self.mod_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self._mod_body = QtWidgets.QWidget(self.mod_scroll)
        mod_outer = QtWidgets.QVBoxLayout(self._mod_body)
        mod_outer.setContentsMargins(0, 2, 4, 4)
        mod_outer.setSpacing(6)
        self._mod_no_match = QtWidgets.QLabel("No moderation events match this filter.", self._mod_body)
        self._mod_no_match.setObjectName("MutedLabel")
        self._mod_no_match.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._mod_no_match.setContentsMargins(0, 24, 0, 24)
        self._mod_no_match.setVisible(False)
        self._mod_cards_lay = QtWidgets.QVBoxLayout()
        self._mod_cards_lay.setContentsMargins(0, 0, 0, 0)
        self._mod_cards_lay.setSpacing(6)
        mod_outer.addWidget(self._mod_no_match)
        mod_outer.addLayout(self._mod_cards_lay)
        mod_outer.addStretch(1)
        self.mod_scroll.setWidget(self._mod_body)

        self.mod_stack.addWidget(self.mod_empty)
        self.mod_stack.addWidget(self.mod_scroll)
        lay.addWidget(self.mod_stack, 1)
        return w

    def _build_exporter_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 4, 0, 8)
        lay.setSpacing(10)

        card = CardFrame(
            "Scoped Session Report Exporter",
            "Generate schema-versioned Markdown, JSON, or CSV reports with IP/MAC PII redaction (0600 file permissions).",
        )
        ctrl = QtWidgets.QHBoxLayout()
        ctrl.setSpacing(10)
        self.scope_combo = StyledComboBox(min_width=120, max_width=160)
        self.scope_combo.addItems(["combined", "qa", "rehearsal", "moderation"])
        self.fmt_combo = StyledComboBox(min_width=84, max_width=110)
        self.fmt_combo.addItems(["md", "json", "csv"])
        self.redact_chk = ToggleSwitch(qt_text("Redact IPs & MACs (recommended)"), motion=self._motion)
        self.redact_chk.setChecked(True)
        self._save_report_btn = QtWidgets.QPushButton("Export File")
        self._save_report_btn.setObjectName("PrimaryBtn")
        self._save_report_btn.setMinimumHeight(34)
        self._save_report_btn.setIcon(get_icon("export", color=self._tokens.text_on_accent))
        self._save_report_btn.clicked.connect(self._save_report)
        for item in (
            QtWidgets.QLabel("Scope:"),
            self.scope_combo,
            QtWidgets.QLabel("Format:"),
            self.fmt_combo,
            self.redact_chk,
        ):
            ctrl.addWidget(item)
        ctrl.addStretch(1)
        ctrl.addWidget(self._save_report_btn)
        card.body_layout.addLayout(ctrl)

        prev_hdr = QtWidgets.QHBoxLayout()
        prev_hdr.setSpacing(8)
        prev_lbl = QtWidgets.QLabel("Report Preview", card)
        prev_lbl.setObjectName("CardTitle")
        preview_btn = QtWidgets.QPushButton("Generate Preview", card)
        preview_btn.setObjectName("ChipBtn")
        preview_btn.setMinimumHeight(34)
        preview_btn.clicked.connect(self._preview_report)
        self._copy_report_btn = QtWidgets.QPushButton("Copy", card)
        self._copy_report_btn.setObjectName("ChipBtn")
        self._copy_report_btn.setMinimumHeight(34)
        self._copy_report_btn.setIcon(get_icon("copy", color=self._tokens.text))
        self._copy_report_btn.clicked.connect(self._copy_report)
        prev_hdr.addWidget(prev_lbl)
        prev_hdr.addStretch(1)
        prev_hdr.addWidget(preview_btn)
        prev_hdr.addWidget(self._copy_report_btn)
        card.body_layout.addLayout(prev_hdr)

        self.report_preview = QtWidgets.QPlainTextEdit()
        self.report_preview.setProperty("noHoverAnim", True)
        self.report_preview.setReadOnly(True)
        self.report_preview.setPlaceholderText(
            "Click 'Generate Preview' to inspect your scoped Markdown, JSON, or CSV report before exporting…"
        )
        card.body_layout.addWidget(self.report_preview, 1)
        lay.addWidget(card, 1)
        return w

    def focus_search(self) -> bool:
        """Focus the search input of the currently active Stage sub-tab (for Ctrl+F)."""
        cur_idx = self._pages_stack.currentIndex()
        if 0 <= cur_idx < len(self._tab_keys):
            key = self._tab_keys[cur_idx]
            if key == "qa":
                self.qa_search_edit.setFocus()
                self.qa_search_edit.selectAll()
                return True
            if key == "moderation":
                self.mod_search_edit.setFocus()
                self.mod_search_edit.selectAll()
                return True
        return False

    def set_default_search_mode(self, mode: str) -> None:
        norm = normalize_search_mode(mode)
        if self.qa_search_mode_seg.current_key() != norm:
            self.qa_search_mode_seg.set_current(norm, emit=False)
            self._sync_qa_cards()

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        update_search_icon_theme(self.qa_search_edit, tokens)
        update_search_icon_theme(self.mod_search_edit, tokens)
        if hasattr(self, "stage_seg"):
            self.stage_seg.set_theme(tokens)
        if hasattr(self, "qa_search_mode_seg"):
            self.qa_search_mode_seg.set_theme(tokens)
        if hasattr(self, "_copy_report_btn"):
            self._copy_report_btn.setIcon(get_icon("copy", color=tokens.text))
        if hasattr(self, "_save_report_btn"):
            self._save_report_btn.setIcon(get_icon("export", color=tokens.text_on_accent))
        self.qa_empty.set_theme(tokens)
        self.mod_empty.set_theme(tokens)
        for card in self._qa_cards_by_id.values():
            card.set_theme(tokens)
        for row in self.mod_cards:
            row.set_theme(tokens)

    def _toggle_qa_enabled(self) -> None:
        want = not self._qa_enabled

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"Live Audience Q&A {'enabled' if want else 'disabled'}.", "ok")

        self._runner.submit(
            lambda: self._get_backend().set_qa_enabled(want),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _enable_qa_quick(self) -> None:
        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify("Live Audience Q&A enabled.", "ok")

        self._runner.submit(
            lambda: self._get_backend().set_qa_enabled(True),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _set_qa_filter(self, key: str) -> None:
        self._qa_filter = key
        for k, btn in self._qa_filter_btns.items():
            btn.setChecked(k == key)
        self._sync_qa_cards()

    def _set_mod_category(self, key: str) -> None:
        self._mod_category = key
        for k, btn in self._mod_filter_btns.items():
            btn.setChecked(k == key)
        self._rebuild_mod_cards(force=True)

    def _sync_qa_cards(self) -> None:
        items = self._last_qa_items
        if not items:
            for card in self._qa_cards_by_id.values():
                card.setVisible(False)
            self.qa_cards.clear()
            self._qa_no_match.setVisible(False)
            self.qa_stack.setCurrentWidget(self.qa_empty)
            return

        query = self.qa_search_edit.text().strip()
        fuzzy = self.qa_search_mode_seg.current_key() == "fuzzy"
        scored: list[tuple[int, dict[str, Any]]] = []
        for q in items:
            st = _qa_effective_status(q)
            pinned = _qa_is_pinned(q)
            if self._qa_filter == "pinned":
                if not pinned:
                    continue
            elif self._qa_filter != "all" and st != self._qa_filter:
                continue
            score = 0
            if query:
                slide_val = q.get("slide_num") or q.get("slide")
                slide_tok = f"slide {slide_val}" if slide_val else ""
                hay = " ".join(
                    (
                        str(q.get("text") or ""),
                        str(q.get("author") or ""),
                        " ".join(str(t) for t in (q.get("tags") or [])),
                        str(q.get("tag") or ""),
                        slide_tok,
                    )
                )
                ok, score = matches_query(query, hay, fuzzy=fuzzy)
                if not ok:
                    continue
            scored.append((score, q))

        # Sort: When fuzzy-searching, prioritize relevance score; otherwise Pending -> Pinned -> Votes desc
        def _qa_sort_key(pair: tuple[int, dict[str, Any]]) -> tuple[int, int, int, int]:
            sc, q = pair
            st = _qa_effective_status(q)
            rank = 0 if st == "pending" else (1 if _qa_is_pinned(q) else (2 if st == "approved" else 3))
            votes = int(q.get("upvotes", q.get("votes", 0)) or 0)
            rel = -sc if (fuzzy and query) else 0
            return (rel, rank, -votes, 0)

        scored.sort(key=_qa_sort_key)
        filtered = [q for _sc, q in scored]

        all_ids = {str(q.get("id") or "") for q in items if q.get("id")}
        for stale_id in [qid for qid in self._qa_cards_by_id if qid not in all_ids]:
            card = self._qa_cards_by_id.pop(stale_id)
            self._qa_cards_lay.removeWidget(card)
            card.hide()
            card.deleteLater()

        visible_ids = {str(q.get("id") or "") for q in filtered}
        for qid, card in self._qa_cards_by_id.items():
            if qid not in visible_ids:
                card.setVisible(False)

        self._qa_no_match.setVisible(len(filtered) == 0)
        ordered_cards: list[QaQuestionCard] = []
        for pos, q in enumerate(filtered):
            qid = str(q.get("id") or f"idx-{pos}")
            existing = self._qa_cards_by_id.get(qid)
            if existing is None:
                qa_card = QaQuestionCard(q, self._tokens, self._motion, parent=self._qa_body)
                qa_card.actionRequested.connect(self._moderate_qa_card)
                self._qa_cards_by_id[qid] = qa_card
            else:
                qa_card = existing
                qa_card.update_question(q, self._tokens)
            self._qa_cards_lay.insertWidget(pos, qa_card)
            qa_card.setVisible(True)
            ordered_cards.append(qa_card)

        self.qa_cards = ordered_cards
        self.qa_stack.setCurrentWidget(self.qa_scroll)

    def _rebuild_mod_cards(self, *, force: bool = False) -> None:
        events = self._last_mod_events
        query = self.mod_search_edit.text().strip().lower()
        sig = (
            self._mod_category,
            query,
            len(events),
            tuple(
                (str(e.get("ts") or ""), str(e.get("action") or ""), str(e.get("target_ip") or ""))
                for e in events[:25]
            ),
            self._tokens.name,
        )
        if not force and sig == self._last_mod_sig:
            return
        self._last_mod_sig = sig

        self.mod_count_lbl.setText(f"{len(events)} event{'s' if len(events) != 1 else ''}")
        if not events:
            while self._mod_cards_lay.count():
                item = self._mod_cards_lay.takeAt(0)
                w = item.widget() if item is not None else None
                if w is not None:
                    w.hide()
                    w.deleteLater()
            self.mod_cards.clear()
            self._mod_no_match.setVisible(False)
            self.mod_stack.setCurrentWidget(self.mod_empty)
            return

        filtered: list[dict[str, Any]] = []
        for ev in events:
            label, _tone, _icon, cat = _describe_mod_action(str(ev.get("action") or ""))
            if self._mod_category != "all" and cat != self._mod_category:
                continue
            if query:
                hay = " ".join(
                    (
                        label,
                        str(ev.get("action") or ""),
                        str(ev.get("target_name") or ""),
                        str(ev.get("target_ip") or ""),
                        str(ev.get("detail") or ""),
                    )
                ).lower()
                if query not in hay:
                    continue
            filtered.append(ev)

        while self._mod_cards_lay.count():
            item = self._mod_cards_lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.hide()
                w.deleteLater()
        self.mod_cards.clear()

        self._mod_no_match.setVisible(len(filtered) == 0)
        for ev in filtered[:120]:
            row = ModerationEventCard(ev, self._tokens, self._motion, parent=self._mod_body)
            self._mod_cards_lay.addWidget(row)
            self.mod_cards.append(row)
        self.mod_stack.setCurrentWidget(self.mod_scroll)

    def refresh(self, snapshot: dict[str, Any]) -> None:
        qa = snapshot.get("qa") or {}
        questions = (
            list(qa.get("items") or []) + list(qa.get("questions") or []) + list(qa.get("pending") or [])
        )
        seen_ids: set[str] = set()
        deduped: list[dict[str, Any]] = []
        for q in questions:
            if not isinstance(q, dict):
                continue
            qid = str(q.get("id") or "")
            if qid and qid not in seen_ids:
                seen_ids.add(qid)
                deduped.append(q)

        qa_on = bool(qa.get("enabled"))
        self._qa_enabled = qa_on
        pending_n = sum(1 for q in deduped if str(q.get("status") or "").lower() == "pending")
        pend_part = f" · {pending_n} pending" if pending_n > 0 else ""
        self.qa_summary.setText(
            f"Q&A {'Enabled' if qa_on else 'Disabled'} · {len(deduped)} question(s){pend_part}"
        )
        # Hide top Enable button when disabled (the styled EmptyState CTA already handles activation)
        self.qa_toggle_btn.setVisible(qa_on)
        self.qa_toggle_btn.setText(qt_text("Disable Q&A"))

        if self.qa_empty.action_btn is not None:
            self.qa_empty.action_btn.setVisible(not qa_on)
        self._last_qa_items = deduped
        self._sync_qa_cards()

        events = [e for e in (snapshot.get("moderation_events") or []) if isinstance(e, dict)]
        self._last_mod_events = events
        self._rebuild_mod_cards(force=False)

    def _moderate_qa_card(self, qid: str, action: str) -> None:
        if not qid:
            return

        def _done(_r: Any) -> None:
            card = self._qa_cards_by_id.get(qid)
            if card is not None:
                card.set_busy(False)
            self._on_mutated()
            friendly = {
                "answer": "Question marked answered.",
                "reopen": "Question reopened.",
                "star": "Question pinned.",
                "unstar": "Question unpinned.",
                "approve": "Question approved.",
                "decline": "Question declined.",
                "dismiss": "Question dismissed.",
            }.get(action, f"Q&A {action} applied.")
            self._notify(friendly, "ok")

        def _err(msg: str) -> None:
            card = self._qa_cards_by_id.get(qid)
            if card is not None:
                card.set_busy(False)
            self._notify(msg, "err")

        self._runner.submit(
            lambda: self._get_backend().moderate_qa(qid, action),
            on_done=_done,
            on_error=_err,
        )

    def _preview_report(self) -> None:
        scope = self.scope_combo.currentText()
        fmt = self.fmt_combo.currentText()
        redact = self.redact_chk.isChecked()
        self._runner.submit(
            lambda: self._get_backend().export_report(scope=scope, fmt=fmt, redact=redact),
            on_done=lambda res: self.report_preview.setPlainText(res[0]),
            on_error=lambda e: self._notify(f"Report error: {e}", "err"),
        )

    def _copy_report(self) -> None:
        text = self.report_preview.toPlainText()
        if not text:
            self._preview_report()
            return
        QtWidgets.QApplication.clipboard().setText(text)
        self._notify("Copied report to clipboard.", "ok")

    def _save_report(self) -> None:
        scope = self.scope_combo.currentText()
        fmt = self.fmt_combo.currentText()
        redact = self.redact_chk.isChecked()
        ext_map = {"md": "Markdown (*.md)", "json": "JSON (*.json)", "csv": "CSV (*.csv)"}
        dest, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Export Scoped Session Report",
            f"slider-{scope}-report.{fmt}",
            ext_map.get(fmt, "All Files (*)"),
        )
        if not dest:
            return

        def _done(res: Any) -> None:
            self.report_preview.setPlainText(res[0])
            self._notify(f"Saved report to {res[1]}", "ok")

        self._runner.submit(
            lambda: self._get_backend().export_report(
                scope=scope, fmt=fmt, redact=redact, dest=Path(dest)
            ),
            on_done=_done,
            on_error=lambda e: self._notify(f"Export failed: {e}", "err"),
        )
