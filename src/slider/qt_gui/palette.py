"""VS Code-style top-docked Command Palette (Ctrl+K) with category pills and keycap badges."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6 import QtCore, QtGui, QtWidgets

from .animations import MotionConfig, animate_dialog_entrance
from .icons import get_icon

_CATEGORY_ICONS: dict[str, str] = {
    "Navigate": "home",
    "Mode": "room",
    "Security": "shield",
    "Room": "eraser",
    "Diagnostics": "bug",
    "Updates": "update",
    "Daemon": "attach",
    "Appearance": "sun",
    "Settings": "settings",
    "Server": "stop",
}

_ROLE_CATEGORY = QtCore.Qt.ItemDataRole.UserRole + 1
_ROLE_TITLE = QtCore.Qt.ItemDataRole.UserRole + 2
_ROLE_SHORTCUT = QtCore.Qt.ItemDataRole.UserRole + 3


@dataclass(frozen=True, slots=True)
class PaletteAction:
    """Single searchable entry inside the Command Palette."""

    title: str
    category: str
    shortcut: str
    callback: Callable[[], None]


class _PaletteItemDelegate(QtWidgets.QStyledItemDelegate):
    """Renders dense 30px VS Code Quick-Open rows: icon · category pill · title · keycap chips."""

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

        pal = option.palette
        if selected:
            bg = pal.highlight().color()
            bg.setAlpha(62)
            painter.setBrush(bg)
            border = pal.highlight().color()
            border.setAlpha(155)
            painter.setPen(QtGui.QPen(border, 1))
            painter.drawRoundedRect(rect, 6, 6)
        elif hovered:
            bg = pal.button().color()
            bg.setAlpha(140)
            painter.setBrush(bg)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, 6, 6)

        x = rect.left() + 8
        cy = rect.center().y()

        icon = index.data(QtCore.Qt.ItemDataRole.DecorationRole)
        if isinstance(icon, QtGui.QIcon) and not icon.isNull():
            icon.paint(painter, QtCore.QRect(x, cy - 8, 16, 16))
            x += 24

        category = str(index.data(_ROLE_CATEGORY) or "")
        title = str(index.data(_ROLE_TITLE) or index.data(QtCore.Qt.ItemDataRole.DisplayRole) or "")
        shortcut = str(index.data(_ROLE_SHORTCUT) or "")

        # Right-aligned keycap chip(s)
        right_edge = rect.right() - 8
        if shortcut:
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
        return QtCore.QSize(0, 30)


class CommandPaletteDialog(QtWidgets.QDialog):
    """VS Code-style top-docked fuzzy-searchable command palette launched via Ctrl+K."""

    def __init__(
        self,
        actions: list[PaletteAction],
        *,
        motion: MotionConfig | None = None,
        icon_color: str = "#98a2b3",
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Command Palette")
        self.setWindowFlags(QtCore.Qt.WindowType.Dialog | QtCore.Qt.WindowType.FramelessWindowHint)
        self.setModal(True)
        self._motion = motion or MotionConfig()
        self._icon_color = icon_color
        self._actions = list(actions)
        self._filtered: list[PaletteAction] = []
        self._build_ui()
        self._apply_adaptive_size(parent)
        self._apply_filter("")
        self._dock_top_center(parent)

    def _apply_adaptive_size(self, parent: QtWidgets.QWidget | None) -> None:
        """Scale palette wide & crisp like VS Code Quick Open."""
        win = parent.window() if parent is not None else None
        if win is not None and win.width() > 0 and win.height() > 0:
            w = max(540, min(780, int(win.width() * 0.68)))
            h = max(360, min(520, int(win.height() * 0.58)))
        else:
            w, h = 640, 440
        self.setMinimumSize(500, 340)
        self.resize(w, h)

    def _dock_top_center(self, parent: QtWidgets.QWidget | None) -> None:
        win = parent.window() if parent is not None else None
        if win is not None and win.width() > 0:
            geo = win.geometry()
            x = geo.x() + max(0, (geo.width() - self.width()) // 2)
            y = geo.y() + 48
            self.move(x, y)

    def _build_ui(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        frame = QtWidgets.QFrame(self)
        frame.setObjectName("PaletteFrame")
        outer.addWidget(frame)

        lay = QtWidgets.QVBoxLayout(frame)
        lay.setContentsMargins(10, 10, 10, 8)
        lay.setSpacing(6)

        self.query_edit = QtWidgets.QLineEdit(frame)
        self.query_edit.setPlaceholderText("> Type a command, page, mode, or action…")
        self.query_edit.setMinimumHeight(34)
        self.query_edit.setClearButtonEnabled(True)
        self.query_edit.textChanged.connect(self._apply_filter)
        self.query_edit.returnPressed.connect(self._execute_current)
        self.query_edit.installEventFilter(self)
        lay.addWidget(self.query_edit)

        self._toggle_sc = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+K"), self)
        self._toggle_sc.setContext(QtCore.Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._toggle_sc.activated.connect(self.reject)

        self.list_widget = QtWidgets.QListWidget(frame)
        self.list_widget.setItemDelegate(_PaletteItemDelegate(self.list_widget))
        self.list_widget.setMouseTracking(True)
        self.list_widget.setUniformItemSizes(True)
        self.list_widget.setSpacing(1)
        self.list_widget.itemActivated.connect(lambda _it: self._execute_current())
        self.list_widget.itemClicked.connect(lambda _it: self._execute_current())
        lay.addWidget(self.list_widget, 1)

        hint = QtWidgets.QLabel("Enter run  ·  ↑↓ navigate  ·  Ctrl+K / Esc close", frame)
        hint.setObjectName("MutedLabel")
        hint.setStyleSheet("font-size: 11px; padding: 0 4px;")
        lay.addWidget(hint)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        animate_dialog_entrance(self, self._motion)
        self.query_edit.setFocus()

    def _apply_filter(self, query: str) -> None:
        q = (query or "").strip().lstrip(">").strip().lower()
        self.list_widget.clear()
        self._filtered = []
        for act in self._actions:
            hay = f"{act.category} {act.title} {act.shortcut}".lower()
            if not q or all(tok in hay for tok in q.split()):
                self._filtered.append(act)
                suffix = f" [{act.shortcut}]" if act.shortcut else ""
                item = QtWidgets.QListWidgetItem(
                    get_icon(_CATEGORY_ICONS.get(act.category, "command"), color=self._icon_color),
                    f"{act.category} · {act.title}{suffix}",
                )
                item.setData(_ROLE_CATEGORY, act.category)
                item.setData(_ROLE_TITLE, act.title)
                item.setData(_ROLE_SHORTCUT, act.shortcut)
                item.setSizeHint(QtCore.QSize(0, 30))
                self.list_widget.addItem(item)
        if self._filtered:
            self.list_widget.setCurrentRow(0)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if watched is self.query_edit and event.type() in (
            QtCore.QEvent.Type.KeyPress,
            QtCore.QEvent.Type.ShortcutOverride,
        ):
            key_ev = event
            if isinstance(key_ev, QtGui.QKeyEvent):
                is_ctrl_k = key_ev.key() == QtCore.Qt.Key.Key_K and bool(
                    key_ev.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier
                )
                if is_ctrl_k:
                    key_ev.accept()
                    if event.type() == QtCore.QEvent.Type.KeyPress:
                        self.reject()
                    return True
                if key_ev.key() in (QtCore.Qt.Key.Key_Down, QtCore.Qt.Key.Key_Up) and (
                    event.type() == QtCore.QEvent.Type.KeyPress
                ):
                    self.keyPressEvent(key_ev)
                    return True
        return bool(super().eventFilter(watched, event))

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        key = event.key()
        if key == QtCore.Qt.Key.Key_Escape or (
            key == QtCore.Qt.Key.Key_K
            and bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier)
        ):
            self.reject()
            return
        if key in (QtCore.Qt.Key.Key_Down, QtCore.Qt.Key.Key_Up):
            count = self.list_widget.count()
            if count > 0:
                cur = self.list_widget.currentRow()
                nxt = (cur + 1) % count if key == QtCore.Qt.Key.Key_Down else (cur - 1) % count
                self.list_widget.setCurrentRow(nxt)
            return
        super().keyPressEvent(event)

    def _execute_current(self) -> None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._filtered):
            act = self._filtered[row]
            self.accept()
            act.callback()
