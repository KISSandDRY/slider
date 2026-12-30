"""VS Code-style top-docked Command Palette (Ctrl+K) with scopes, fuzzy search, recents, badges & confirm."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6 import QtCore, QtGui, QtWidgets

from .._search import fuzzy_score, normalize_search_mode
from .animations import MotionConfig, animate_dialog_entrance
from .icons import enable_styled_clear_button, get_icon
from .theme import ThemeTokens, get_theme, parse_qcolor

_CATEGORY_ICONS: dict[str, str] = {
    "Navigate": "home",
    "Mode": "room",
    "Security": "shield",
    "Room": "eraser",
    "Client": "clients",
    "Diagnostics": "bug",
    "Updates": "update",
    "Daemon": "attach",
    "Appearance": "sun",
    "Settings": "settings",
    "Server": "stop",
    "Recent": "refresh",
}

_ROLE_CATEGORY = QtCore.Qt.ItemDataRole.UserRole + 1
_ROLE_TITLE = QtCore.Qt.ItemDataRole.UserRole + 2
_ROLE_SHORTCUT = QtCore.Qt.ItemDataRole.UserRole + 3
_ROLE_BADGE = QtCore.Qt.ItemDataRole.UserRole + 4
_ROLE_BADGE_TONE = QtCore.Qt.ItemDataRole.UserRole + 5
_ROLE_ARMED = QtCore.Qt.ItemDataRole.UserRole + 6
_ROLE_DISABLED = QtCore.Qt.ItemDataRole.UserRole + 7


@dataclass(frozen=True, slots=True)
class PaletteAction:
    """Single searchable entry inside the Command Palette."""

    title: str
    category: str
    shortcut: str
    callback: Callable[[], None]
    action_id: str = ""
    aliases: tuple[str, ...] = ()
    badge: str = ""
    badge_tone: str = "neutral"
    scope: str = "command"  # command (>) | client (@) | mode (:) | setting (/)
    destructive: bool = False
    enabled: bool = True
    disabled_reason: str = ""


class _PaletteItemDelegate(QtWidgets.QStyledItemDelegate):
    """Renders crisp 34px VS Code Quick-Open rows: icon · category · title · live badge · keycaps."""

    def __init__(
        self,
        tokens: ThemeTokens,
        parent: QtCore.QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens

    def _badge_colors(self, tone: str) -> tuple[QtGui.QColor, QtGui.QColor, QtGui.QColor]:
        t = self._tokens
        p = lambda c: parse_qcolor(c, QtGui)  # noqa: E731
        mapping = {
            "ok": (p(t.ok_bg), p(t.ok_border), p(t.ok_text)),
            "warn": (p(t.warn_bg), p(t.warn_border), p(t.warn_text)),
            "err": (p(t.err_bg), p(t.err_border), p(t.err_text)),
            "accent": (p(t.accent_soft), p(t.accent_border), p(t.accent_text)),
            "info": (p(t.info_bg), p(t.info_border), p(t.info_text)),
        }
        return mapping.get(tone, (p(t.surface_2), p(t.border_strong), p(t.muted)))

    def paint(
        self,
        painter: QtGui.QPainter,
        option: QtWidgets.QStyleOptionViewItem,
        index: QtCore.QModelIndex | QtCore.QPersistentModelIndex,
    ) -> None:
        painter.save()
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        rect = option.rect.adjusted(2, 1, -2, -1)
        selected = bool(option.state & QtWidgets.QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QtWidgets.QStyle.StateFlag.State_MouseOver)
        armed = bool(index.data(_ROLE_ARMED))
        disabled = bool(index.data(_ROLE_DISABLED))

        pal = option.palette
        if armed:
            bg = QtGui.QColor("#ef4444")
            bg.setAlpha(60)
            painter.setBrush(bg)
            painter.setPen(QtGui.QPen(QtGui.QColor("#ef4444"), 1.2))
            painter.drawRoundedRect(rect, 7, 7)
        elif selected:
            bg = pal.highlight().color()
            bg.setAlpha(62)
            painter.setBrush(bg)
            border = pal.highlight().color()
            border.setAlpha(155)
            painter.setPen(QtGui.QPen(border, 1))
            painter.drawRoundedRect(rect, 7, 7)
        elif hovered:
            bg = pal.button().color()
            bg.setAlpha(140)
            painter.setBrush(bg)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, 7, 7)

        x = rect.left() + 8
        cy = rect.center().y()
        if disabled:
            painter.setOpacity(0.48)

        icon = index.data(QtCore.Qt.ItemDataRole.DecorationRole)
        if isinstance(icon, QtGui.QIcon) and not icon.isNull():
            icon.paint(painter, QtCore.QRect(x, cy - 8, 16, 16))
            x += 24

        category = str(index.data(_ROLE_CATEGORY) or "")
        title = str(index.data(_ROLE_TITLE) or index.data(QtCore.Qt.ItemDataRole.DisplayRole) or "")
        shortcut = str(index.data(_ROLE_SHORTCUT) or "")
        badge = "Press Enter again to confirm" if armed else str(index.data(_ROLE_BADGE) or "")
        badge_tone = "err" if armed else str(index.data(_ROLE_BADGE_TONE) or "neutral")

        # Right-aligned keycap chip(s)
        right_edge = rect.right() - 8
        if shortcut and not armed:
            key_font = QtGui.QFont(option.font)
            key_font.setPixelSize(max(10, option.font.pixelSize() - 2))
            key_font.setWeight(QtGui.QFont.Weight.DemiBold)
            painter.setFont(key_font)
            fm_k = QtGui.QFontMetrics(key_font)
            parts = [p for p in shortcut.split("+") if p]
            if shortcut.endswith("+") and not parts[-1:]:
                parts.append("+")
            elif shortcut.endswith("++"):
                parts = [p for p in shortcut[:-1].split("+") if p] + ["+"]
            for part in reversed(parts):
                kw = fm_k.horizontalAdvance(part) + 10
                kh = 18
                krect = QtCore.QRect(right_edge - kw, cy - kh // 2, kw, kh)
                chip_bg = pal.button().color()
                chip_bg.setAlpha(200)
                painter.setBrush(chip_bg)
                chip_bd = pal.mid().color()
                chip_bd.setAlpha(140)
                painter.setPen(QtGui.QPen(chip_bd, 1))
                painter.drawRoundedRect(krect, 4, 4)
                painter.setPen(pal.text().color())
                painter.drawText(krect, QtCore.Qt.AlignmentFlag.AlignCenter, part)
                right_edge -= kw + 4

        # Live state badge pill (right of title) — uses ThemeTokens for crisp contrast in every theme
        if badge:
            b_font = QtGui.QFont(option.font)
            b_font.setPixelSize(max(10, option.font.pixelSize() - 2))
            b_font.setWeight(QtGui.QFont.Weight.DemiBold)
            painter.setFont(b_font)
            fm_b = QtGui.QFontMetrics(b_font)
            bw = fm_b.horizontalAdvance(badge) + 14
            bh = max(20, fm_b.height() + 4)
            brect = QtCore.QRect(right_edge - bw, cy - bh // 2, bw, bh)
            bbg, bbd, bfg = self._badge_colors(badge_tone)
            painter.setBrush(bbg)
            painter.setPen(QtGui.QPen(bbd, 1.0))
            painter.drawRoundedRect(brect, 9, 9)
            painter.setPen(bfg)
            painter.drawText(brect, QtCore.Qt.AlignmentFlag.AlignCenter, badge)
            right_edge -= bw + 6

        # Category pill
        if category:
            cat_font = QtGui.QFont(option.font)
            cat_font.setPixelSize(max(10, option.font.pixelSize() - 2))
            cat_font.setWeight(QtGui.QFont.Weight.Medium)
            painter.setFont(cat_font)
            fm_c = QtGui.QFontMetrics(cat_font)
            cw = fm_c.horizontalAdvance(category) + 12
            ch = 18
            crect = QtCore.QRect(x, cy - ch // 2, cw, ch)
            cbg = pal.button().color()
            cbg.setAlpha(165)
            painter.setBrush(cbg)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.drawRoundedRect(crect, 5, 5)
            muted = pal.placeholderText().color()
            painter.setPen(muted)
            painter.drawText(crect, QtCore.Qt.AlignmentFlag.AlignCenter, category)
            x += cw + 8

        # Command title
        title_font = QtGui.QFont(option.font)
        title_font.setWeight(QtGui.QFont.Weight.DemiBold if selected else QtGui.QFont.Weight.Normal)
        painter.setFont(title_font)
        painter.setPen(pal.text().color())
        avail_w = max(40, right_edge - x - 4)
        elided = QtGui.QFontMetrics(title_font).elidedText(
            title, QtCore.Qt.TextElideMode.ElideRight, avail_w
        )
        painter.drawText(
            QtCore.QRect(x, rect.top(), avail_w, rect.height()),
            QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft,
            elided,
        )
        painter.restore()

    def sizeHint(
        self,
        option: QtWidgets.QStyleOptionViewItem,
        index: QtCore.QModelIndex | QtCore.QPersistentModelIndex,
    ) -> QtCore.QSize:
        return QtCore.QSize(0, 34)


class CommandPaletteDialog(QtWidgets.QDialog):
    """VS Code-style top-docked searchable command palette launched via Ctrl+K."""

    def __init__(
        self,
        actions: list[PaletteAction],
        *,
        motion: MotionConfig | None = None,
        tokens: ThemeTokens | None = None,
        icon_color: str = "#98a2b3",
        search_mode: str = "fuzzy",
        include_settings: bool = True,
        include_moderation: bool = True,
        recent_ids: list[str] | None = None,
        on_executed: Callable[[str], None] | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Command Palette")
        self.setWindowFlags(
            QtCore.Qt.WindowType.Dialog
            | QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet("QDialog { background: transparent; border: none; }")
        self.setModal(True)
        self._motion = motion or MotionConfig()
        self._tokens = tokens or get_theme("dark")
        self._icon_color = tokens.muted if tokens is not None else icon_color
        self._search_mode = normalize_search_mode(search_mode)
        self._include_settings = bool(include_settings)
        self._include_moderation = bool(include_moderation)
        self._actions = list(actions)
        self._recent_ids = list(recent_ids or [])
        self._on_executed = on_executed
        self._filtered: list[PaletteAction] = []
        self._armed_row: int = -1
        self._build_ui()
        self._apply_adaptive_size(parent)
        self._apply_filter("")
        self._dock_top_center(parent)

    def _apply_adaptive_size(self, parent: QtWidgets.QWidget | None) -> None:
        win = parent.window() if parent is not None else None
        if win is not None and win.width() > 0 and win.height() > 0:
            w = max(560, min(800, int(win.width() * 0.68)))
            h = max(380, min(540, int(win.height() * 0.60)))
        else:
            w, h = 660, 460
        self.setMinimumSize(520, 350)
        self.resize(w, h)

    def _dock_top_center(self, parent: QtWidgets.QWidget | None) -> None:
        win = parent.window() if parent is not None else None
        if win is not None and win.width() > 0:
            geo = win.geometry()
            x = geo.x() + max(0, (geo.width() - self.width()) // 2)
            y = geo.y() + 44
            self.move(x, y)

    def _build_ui(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        frame = QtWidgets.QFrame(self)
        frame.setObjectName("PaletteFrame")
        outer.addWidget(frame)

        lay = QtWidgets.QVBoxLayout(frame)
        lay.setContentsMargins(12, 12, 12, 10)
        lay.setSpacing(6)

        scope_parts = ["commands (>)"]
        hint_scopes = ["> cmds"]
        if self._include_moderation:
            scope_parts.append("clients (@)")
            hint_scopes.append("@ clients")
        scope_parts.append("modes (:)")
        hint_scopes.append(": modes")
        if self._include_settings:
            scope_parts.append("settings (/)")
            hint_scopes.append("/ settings")

        self.query_edit = QtWidgets.QLineEdit(frame)
        self.query_edit.setPlaceholderText(f"Search {', '.join(scope_parts)}")
        self.query_edit.setMinimumHeight(36)
        enable_styled_clear_button(self.query_edit, fg_color=self._icon_color)
        self.query_edit.addAction(
            get_icon("search", color=self._icon_color),
            QtWidgets.QLineEdit.ActionPosition.LeadingPosition,
        )
        self.query_edit.textChanged.connect(self._apply_filter)
        self.query_edit.returnPressed.connect(self._execute_current)
        self.query_edit.installEventFilter(self)
        lay.addWidget(self.query_edit)

        self._toggle_sc = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+K"), self)
        self._toggle_sc.setContext(QtCore.Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._toggle_sc.activated.connect(self.reject)

        self.list_widget = QtWidgets.QListWidget(frame)
        self.list_widget.setItemDelegate(_PaletteItemDelegate(self._tokens, self.list_widget))
        self.list_widget.setMouseTracking(True)
        self.list_widget.setUniformItemSizes(True)
        self.list_widget.setSpacing(2)
        self.list_widget.currentRowChanged.connect(self._on_row_changed)
        self.list_widget.itemClicked.connect(lambda _it: self._execute_current())
        lay.addWidget(self.list_widget, 1)

        mode_tag = "Fuzzy" if self._search_mode == "fuzzy" else "Regular"
        hint = QtWidgets.QLabel(
            f"Enter run  ·  ↑↓ move  ·  {'  '.join(hint_scopes)}  ·  {mode_tag}  ·  Ctrl+K close",
            frame,
        )
        hint.setObjectName("MutedLabel")
        hint.setStyleSheet("padding: 2px 4px;")
        lay.addWidget(hint)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        animate_dialog_entrance(self, self._motion)
        self.query_edit.setFocus()

    def _clear_armed(self) -> None:
        if 0 <= self._armed_row < self.list_widget.count():
            it = self.list_widget.item(self._armed_row)
            if it is not None:
                it.setData(_ROLE_ARMED, False)
        self._armed_row = -1

    def _on_row_changed(self, row: int) -> None:
        if row != self._armed_row:
            self._clear_armed()

    @staticmethod
    def _parse_scope_query(raw: str) -> tuple[str | None, str]:
        txt = (raw or "").strip()
        if not txt:
            return None, ""
        prefix_map = {">": "command", "@": "client", ":": "mode", "/": "setting"}
        if txt[0] in prefix_map:
            return prefix_map[txt[0]], txt[1:].strip()
        return None, txt

    @staticmethod
    def _regular_score(query: str, title: str, hay: str) -> int | None:
        tokens = [tok for tok in query.lower().split() if tok]
        if not tokens:
            return 0
        hay_l = hay.lower()
        if not all(tok in hay_l for tok in tokens):
            return None
        title_l = title.lower()
        q_l = query.lower()
        if title_l == q_l:
            return 400
        if title_l.startswith(q_l):
            return 300
        if q_l in title_l:
            return 220
        if all(tok in title_l for tok in tokens):
            return 160
        return 100

    def _apply_filter(self, query: str) -> None:
        self._clear_armed()
        scope_filter, q = self._parse_scope_query(query)
        self.list_widget.clear()
        self._filtered = []

        recent_rank = {aid: idx for idx, aid in enumerate(self._recent_ids[:5])}
        scored: list[tuple[int, int, int, PaletteAction]] = []
        for idx, act in enumerate(self._actions):
            if scope_filter is not None and act.scope != scope_filter:
                continue
            aid = act.action_id or act.title
            if not q:
                is_recent = 0 if aid in recent_rank else 1
                rec_ord = recent_rank.get(aid, 99)
                en_ord = 0 if act.enabled else 1
                scored.append((is_recent, rec_ord, en_ord * 10000 + idx, act))
            else:
                alias_txt = " ".join(act.aliases)
                hay = f"{act.title} {act.category} {alias_txt} {act.shortcut} {act.badge}"
                if self._search_mode == "regular":
                    sc = self._regular_score(q, act.title, hay)
                else:
                    sc = fuzzy_score(q, hay)
                if sc is not None:
                    rec_bonus = 25 if aid in recent_rank else 0
                    en_pen = 0 if act.enabled else -200
                    scored.append((0, -(sc + rec_bonus + en_pen), idx, act))

        scored.sort(key=lambda t: (t[0], t[1], t[2]))
        for _g, _s, _i, act in scored:
            self._filtered.append(act)
            suffix = f" [{act.shortcut}]" if act.shortcut else ""
            item = QtWidgets.QListWidgetItem(
                get_icon(_CATEGORY_ICONS.get(act.category, "command"), color=self._icon_color),
                f"{act.category} · {act.title}{suffix}",
            )
            item.setData(_ROLE_CATEGORY, act.category)
            item.setData(_ROLE_TITLE, act.title)
            item.setData(_ROLE_SHORTCUT, act.shortcut)
            badge = act.disabled_reason if (not act.enabled and act.disabled_reason) else act.badge
            tone = "warn" if (not act.enabled and act.disabled_reason) else act.badge_tone
            item.setData(_ROLE_BADGE, badge)
            item.setData(_ROLE_BADGE_TONE, tone)
            item.setData(_ROLE_ARMED, False)
            item.setData(_ROLE_DISABLED, not act.enabled)
            item.setSizeHint(QtCore.QSize(0, 34))
            self.list_widget.addItem(item)
        if self._filtered:
            self.list_widget.setCurrentRow(0)

    def _move_row(self, delta: int) -> None:
        count = self.list_widget.count()
        if count > 0:
            cur = self.list_widget.currentRow()
            nxt = (cur + delta) % count
            self.list_widget.setCurrentRow(nxt)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if (
            watched is self.query_edit
            and event.type()
            in (
                QtCore.QEvent.Type.KeyPress,
                QtCore.QEvent.Type.ShortcutOverride,
            )
            and isinstance(event, QtGui.QKeyEvent)
        ):
            mods = event.modifiers()
            ctrl = bool(mods & QtCore.Qt.KeyboardModifier.ControlModifier)
            key = event.key()
            if ctrl and key == QtCore.Qt.Key.Key_K:
                event.accept()
                if event.type() == QtCore.QEvent.Type.KeyPress:
                    self.reject()
                return True
            if ctrl and key in (QtCore.Qt.Key.Key_N, QtCore.Qt.Key.Key_P):
                event.accept()
                if event.type() == QtCore.QEvent.Type.KeyPress:
                    self._move_row(1 if key == QtCore.Qt.Key.Key_N else -1)
                return True
            if key in (QtCore.Qt.Key.Key_Down, QtCore.Qt.Key.Key_Up) and (
                event.type() == QtCore.QEvent.Type.KeyPress
            ):
                self._move_row(1 if key == QtCore.Qt.Key.Key_Down else -1)
                return True
        return bool(super().eventFilter(watched, event))

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        key = event.key()
        ctrl = bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier)
        if key == QtCore.Qt.Key.Key_Escape:
            if self._armed_row >= 0:
                self._clear_armed()
                return
            self.reject()
            return
        if ctrl and key == QtCore.Qt.Key.Key_K:
            self.reject()
            return
        if key == QtCore.Qt.Key.Key_Down or (ctrl and key == QtCore.Qt.Key.Key_N):
            self._move_row(1)
            return
        if key == QtCore.Qt.Key.Key_Up or (ctrl and key == QtCore.Qt.Key.Key_P):
            self._move_row(-1)
            return
        if key in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter):
            self._execute_current()
            return
        super().keyPressEvent(event)

    def _execute_current(self) -> None:
        row = self.list_widget.currentRow()
        if not (0 <= row < len(self._filtered)):
            return
        act = self._filtered[row]
        if not act.enabled:
            return
        if act.destructive and self._armed_row != row:
            self._clear_armed()
            self._armed_row = row
            it = self.list_widget.item(row)
            if it is not None:
                it.setData(_ROLE_ARMED, True)
            self.list_widget.viewport().update()
            return
        self._clear_armed()
        if self._on_executed is not None:
            self._on_executed(act.action_id or act.title)
        self.accept()
        act.callback()
