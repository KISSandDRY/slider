"""Reusable styled Qt 6 cockpit widgets (cards, StyledComboBox, AnimatedCheckBox, responsive SegmentedControl)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import time
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from .animations import AnimatedStackedWidget, MotionConfig
from .dialogs import ConfirmDialog
from .icons import get_icon, qt_text
from .theme import ThemeTokens, parse_qcolor


def cap_field(widget: QtWidgets.QWidget, max_width: int = 320) -> QtWidgets.QWidget:
    """Prevent form inputs and comboboxes from stretching awkwardly across wide monitors."""
    widget.setMaximumWidth(max_width)
    return widget


def configure_table_headers(
    header: QtWidgets.QHeaderView,
    *,
    stretch_col: int = -1,
    initial_widths: dict[int, int] | None = None,
    min_section_size: int = 64,
) -> None:
    """Make table/tree columns user-resizable with visible dividers and smart default widths."""
    header.setMinimumSectionSize(min_section_size)
    header.setHighlightSections(False)
    header.setSectionsClickable(True)
    header.setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Interactive)
    if initial_widths:
        for col, width in initial_widths.items():
            if col < header.count():
                header.resizeSection(col, width)
    if stretch_col >= 0 and stretch_col < header.count():
        header.setStretchLastSection(stretch_col == header.count() - 1)
        header.setSectionResizeMode(stretch_col, QtWidgets.QHeaderView.ResizeMode.Stretch)
    else:
        header.setStretchLastSection(True)


def _paint_spinbox_arrows(widget: QtWidgets.QAbstractSpinBox, hovered: bool) -> None:
    """Paint crisp theme-tinted up/down chevron arrows inside spinbox subcontrol rects."""
    opt = QtWidgets.QStyleOptionSpinBox()
    widget.initStyleOption(opt)
    style = widget.style()
    up_rect = style.subControlRect(
        QtWidgets.QStyle.ComplexControl.CC_SpinBox,
        opt,
        QtWidgets.QStyle.SubControl.SC_SpinBoxUp,
        widget,
    )
    down_rect = style.subControlRect(
        QtWidgets.QStyle.ComplexControl.CC_SpinBox,
        opt,
        QtWidgets.QStyle.SubControl.SC_SpinBoxDown,
        widget,
    )
    painter = QtGui.QPainter(widget)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    fg = widget.palette().color(QtGui.QPalette.ColorRole.Text)
    if not widget.isEnabled():
        fg.setAlpha(90)
    elif not hovered:
        fg.setAlpha(205)
    pen = QtGui.QPen(fg, 1.55)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)

    if up_rect.isValid():
        cx = up_rect.center().x() + 0.5
        cy = up_rect.center().y() + 1.0
        painter.drawPolyline(
            QtGui.QPolygonF(
                [
                    QtCore.QPointF(cx - 3.2, cy + 1.5),
                    QtCore.QPointF(cx, cy - 1.8),
                    QtCore.QPointF(cx + 3.2, cy + 1.5),
                ]
            )
        )
    if down_rect.isValid():
        cx = down_rect.center().x() + 0.5
        cy = down_rect.center().y() + 0.5
        painter.drawPolyline(
            QtGui.QPolygonF(
                [
                    QtCore.QPointF(cx - 3.2, cy - 1.5),
                    QtCore.QPointF(cx, cy + 1.8),
                    QtCore.QPointF(cx + 3.2, cy - 1.5),
                ]
            )
        )
    painter.end()


class AnimatedMenu(QtWidgets.QMenu):
    """QMenu with a crisp 5px visual gap below top QMenuBar and smooth Wayland-safe entrance."""

    def __init__(self, title: str = "", parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(title, parent)
        self._anim: QtCore.QPropertyAnimation | None = None
        self._gap_applied = False

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        # Offset top-level dropdown menus by +5px below the menu bar so they float cleanly
        if isinstance(self.parentWidget(), QtWidgets.QMenuBar) and not self._gap_applied:
            self._gap_applied = True
            self.move(self.x(), self.y() + 5)
        app = QtWidgets.QApplication.instance()
        reduced = app is not None and bool(app.property("slider_reduce_motion"))
        if reduced:
            return
        target_h = self.sizeHint().height()
        if target_h <= 16:
            return
        self.setMaximumHeight(max(12, round(target_h * 0.55)))
        anim = QtCore.QPropertyAnimation(self, b"maximumHeight", self)
        anim.setDuration(125)
        anim.setStartValue(max(12, round(target_h * 0.55)))
        anim.setEndValue(target_h)
        anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda: self.setMaximumHeight(16777215))
        self._anim = anim
        anim.start()

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self._gap_applied = False
        self.setMaximumHeight(16777215)
        super().hideEvent(event)


class AnimatedMenuBar(QtWidgets.QMenuBar):
    """Top QMenuBar with animated submenus and native window drag on empty bar space."""

    def addMenu(self, *args: Any, **kwargs: Any) -> Any:
        if len(args) == 1 and not kwargs and isinstance(args[0], str):
            menu = AnimatedMenu(args[0], self)
            super().addMenu(menu)
            return menu
        return super().addMenu(*args, **kwargs)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if (
            event.button() == QtCore.Qt.MouseButton.LeftButton
            and self.actionAt(event.position().toPoint()) is None
        ):
            win = self.window()
            if win is not None and win.windowHandle() is not None:
                win.windowHandle().startSystemMove()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if (
            event.button() == QtCore.Qt.MouseButton.LeftButton
            and self.actionAt(event.position().toPoint()) is None
        ):
            win = self.window()
            if win is not None:
                if win.isMaximized():
                    win.showNormal()
                else:
                    win.showMaximized()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)


class DraggableTopBar(QtWidgets.QFrame):
    """Header bar supporting native Wayland/X11/Win32 window dragging on empty space."""

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if child is None or isinstance(child, QtWidgets.QLabel):
                win = self.window()
                if win is not None and win.windowHandle() is not None:
                    win.windowHandle().startSystemMove()
                    event.accept()
                    return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if child is None or isinstance(child, QtWidgets.QLabel):
                win = self.window()
                if win is not None:
                    if win.isMaximized():
                        win.showNormal()
                    else:
                        win.showMaximized()
                    event.accept()
                    return
        super().mouseDoubleClickEvent(event)


class StyledSpinBox(QtWidgets.QSpinBox):
    """QSpinBox with crisp painted up/down chevrons instead of blank QSS step rectangles."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._hovered = False

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        _paint_spinbox_arrows(self, self._hovered)


class StyledDoubleSpinBox(QtWidgets.QDoubleSpinBox):
    """QDoubleSpinBox with crisp painted up/down chevrons matching StyledSpinBox."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._hovered = False

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        _paint_spinbox_arrows(self, self._hovered)


class _DropdownOptionList(QtWidgets.QWidget):
    """Painted dropdown option list with animated gliding hover highlight pill & active checkmark."""

    itemActivated = QtCore.Signal(int)

    def __init__(
        self,
        items: list[str],
        current_index: int,
        *,
        reduced_motion: bool = False,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._items = list(items)
        self._current = current_index
        self._hovered = current_index if 0 <= current_index < len(items) else 0
        self._row_h = 32
        self._pad_v = 5
        self._reduced = reduced_motion
        self._hover_y = float(self._pad_v + max(0, self._hovered) * self._row_h)
        self._hover_alpha = 1.0 if items else 0.0
        self.setMouseTracking(True)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

        self._hover_anim = QtCore.QPropertyAnimation(self, b"hoverY", self)
        self._hover_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._hover_anim.setDuration(0 if reduced_motion else 115)

        total_h = self._pad_v * 2 + max(1, len(self._items)) * self._row_h
        self.setFixedHeight(total_h)

    def _get_hover_y(self) -> float:
        return self._hover_y

    def _set_hover_y(self, y: float) -> None:
        self._hover_y = float(y)
        self.update()

    hoverY = QtCore.Property(float, _get_hover_y, _set_hover_y)

    @property
    def hovered_index(self) -> int:
        return self._hovered

    def set_hovered(self, idx: int, *, animate: bool = True) -> None:
        if not self._items:
            return
        clamped = max(0, min(len(self._items) - 1, idx))
        if clamped == self._hovered and self._hover_alpha >= 0.99:
            return
        self._hovered = clamped
        self._hover_alpha = 1.0
        target_y = float(self._pad_v + clamped * self._row_h)
        if not animate or self._reduced:
            self._hover_anim.stop()
            self._hover_y = target_y
            self.update()
            return
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_y)
        self._hover_anim.setEndValue(target_y)
        self._hover_anim.start()

    def move_selection(self, delta: int) -> None:
        if not self._items:
            return
        self.set_hovered((self._hovered + delta) % len(self._items), animate=True)

    def _index_at(self, y: float) -> int:
        if not self._items:
            return -1
        idx = int((y - self._pad_v) // self._row_h)
        return idx if 0 <= idx < len(self._items) else -1

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        idx = self._index_at(event.position().y())
        if idx >= 0:
            self.set_hovered(idx, animate=True)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            idx = self._index_at(event.position().y())
            if idx >= 0:
                self.itemActivated.emit(idx)
                return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        accent = pal.color(QtGui.QPalette.ColorRole.Highlight)
        text_col = pal.color(QtGui.QPalette.ColorRole.Text)
        w = float(self.width())

        # Subtle tint behind currently active item
        if 0 <= self._current < len(self._items):
            cur_y = float(self._pad_v + self._current * self._row_h)
            cur_bg = QtGui.QColor(accent)
            cur_bg.setAlpha(28)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(cur_bg)
            painter.drawRoundedRect(
                QtCore.QRectF(5.0, cur_y + 1.0, w - 10.0, self._row_h - 2.0), 7.5, 7.5
            )

        # Gliding hover highlight pill
        if self._items and self._hover_alpha > 0.01:
            hov_bg = QtGui.QColor(accent)
            hov_bg.setAlpha(int(48 * self._hover_alpha))
            hov_bd = QtGui.QColor(accent)
            hov_bd.setAlpha(int(95 * self._hover_alpha))
            painter.setPen(QtGui.QPen(hov_bd, 1.0))
            painter.setBrush(hov_bg)
            painter.drawRoundedRect(
                QtCore.QRectF(5.0, self._hover_y + 1.0, w - 10.0, self._row_h - 2.0), 7.5, 7.5
            )

        fm = QtGui.QFontMetrics(self.font())
        for idx, label in enumerate(self._items):
            ry = float(self._pad_v + idx * self._row_h)
            is_cur = idx == self._current
            font = QtGui.QFont(self.font())
            font.setWeight(QtGui.QFont.Weight.DemiBold if is_cur else QtGui.QFont.Weight.Normal)
            painter.setFont(font)
            painter.setPen(accent if is_cur else text_col)
            text_rect = QtCore.QRectF(14.0, ry, max(24.0, w - 40.0), float(self._row_h))
            elided = fm.elidedText(label, QtCore.Qt.TextElideMode.ElideRight, int(text_rect.width()))
            painter.drawText(
                text_rect,
                int(QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft),
                elided,
            )
            if is_cur:
                pen = QtGui.QPen(accent, 1.9)
                pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                cx = w - 21.0
                cy = ry + self._row_h / 2.0
                painter.drawPolyline(
                    QtGui.QPolygonF(
                        [
                            QtCore.QPointF(cx - 4.0, cy + 0.5),
                            QtCore.QPointF(cx - 1.0, cy + 3.6),
                            QtCore.QPointF(cx + 4.8, cy - 3.2),
                        ]
                    )
                )
        painter.end()


class _AnimatedDropdownPopup(QtWidgets.QFrame):
    """Wayland-safe floating dropdown card with opacity + vertical slide entrance."""

    itemSelected = QtCore.Signal(int)
    closed = QtCore.Signal()

    def __init__(self, combo: StyledComboBox) -> None:
        super().__init__(combo)
        self._combo = combo
        self.setWindowFlags(
            QtCore.Qt.WindowType.Popup
            | QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)

        self._outer = QtWidgets.QVBoxLayout(self)
        self._outer.setContentsMargins(0, 6, 0, 6)
        self._outer.setSpacing(0)

        self._card = QtWidgets.QFrame(self)
        self._card.setObjectName("DropdownPopupCard")
        card_lay = QtWidgets.QVBoxLayout(self._card)
        card_lay.setContentsMargins(0, 0, 0, 0)
        card_lay.setSpacing(0)

        self._scroll = QtWidgets.QScrollArea(self._card)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        card_lay.addWidget(self._scroll)

        self._opacity = QtWidgets.QGraphicsOpacityEffect(self._card)
        self._opacity.setOpacity(1.0)
        self._card.setGraphicsEffect(self._opacity)
        self._outer.addWidget(self._card)

        self._list: _DropdownOptionList | None = None
        self._anim_group: QtCore.QParallelAnimationGroup | None = None

    def show_for(self, combo: StyledComboBox) -> None:
        items = [combo.itemText(i) for i in range(combo.count())]
        if not items:
            return
        reduced = False
        app = QtWidgets.QApplication.instance()
        if app is not None and bool(app.property("slider_reduce_motion")):
            reduced = True

        self._list = _DropdownOptionList(
            items,
            combo.currentIndex(),
            reduced_motion=reduced,
            parent=self._scroll,
        )
        self._list.setFont(combo.font())
        self._list.itemActivated.connect(self._select_and_close)
        self._scroll.setWidget(self._list)

        pal = combo.palette()
        bg = pal.color(QtGui.QPalette.ColorRole.Window)
        base = pal.color(QtGui.QPalette.ColorRole.Base)
        text = pal.color(QtGui.QPalette.ColorRole.Text)
        card_bg = base if base.lightness() > bg.lightness() else bg.lighter(115)
        border = QtGui.QColor(text)
        border.setAlpha(48)
        self._card.setStyleSheet(
            f"QFrame#DropdownPopupCard {{"
            f"  background-color: {card_bg.name()};"
            f"  border: 1px solid rgba({border.red()},{border.green()},{border.blue()},{border.alpha()});"
            f"  border-radius: 11px;"
            f"}}"
        )

        fm = QtGui.QFontMetrics(combo.font())
        max_text_w = max((fm.horizontalAdvance(t) for t in items), default=80)
        popup_w = max(combo.width(), min(360, max_text_w + 54))
        max_visible = 8
        list_h = self._list.height()
        vis_h = min(list_h, 10 + max_visible * 32)
        self._scroll.setFixedHeight(vis_h)
        self.setFixedSize(popup_w, vis_h + 12)

        below = combo.mapToGlobal(QtCore.QPoint(0, combo.height() - 2))
        screen = QtGui.QGuiApplication.screenAt(below) or QtGui.QGuiApplication.primaryScreen()
        open_up = False
        pos = QtCore.QPoint(below)
        if screen is not None:
            avail = screen.availableGeometry()
            if pos.y() + self.height() > avail.bottom():
                above = combo.mapToGlobal(QtCore.QPoint(0, -self.height() + 2))
                if above.y() >= avail.top():
                    pos = above
                    open_up = True
            pos.setX(max(avail.left() + 4, min(pos.x(), avail.right() - self.width() - 4)))
        self.move(pos)
        self.show()
        self.setFocus()

        if self._list is not None and combo.currentIndex() >= 0:
            self._scroll.ensureVisible(0, combo.currentIndex() * 32 + 16, 0, 32)

        if reduced:
            self._opacity.setOpacity(1.0)
            return

        if self._anim_group is not None:
            self._anim_group.stop()
        self._opacity.setOpacity(0.0)
        start_y = 6 if open_up else -6
        end_pos = self._card.pos()
        start_pos = QtCore.QPoint(end_pos.x(), end_pos.y() + start_y)
        self._card.move(start_pos)

        fade = QtCore.QPropertyAnimation(self._opacity, b"opacity", self)
        fade.setDuration(140)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        fade.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        slide = QtCore.QPropertyAnimation(self._card, b"pos", self)
        slide.setDuration(140)
        slide.setStartValue(start_pos)
        slide.setEndValue(end_pos)
        slide.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        grp = QtCore.QParallelAnimationGroup(self)
        grp.addAnimation(fade)
        grp.addAnimation(slide)
        self._anim_group = grp
        grp.start()

    def _select_and_close(self, idx: int) -> None:
        self.itemSelected.emit(idx)
        self.close()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        key = event.key()
        if key == QtCore.Qt.Key.Key_Escape:
            self.close()
            return
        if self._list is not None:
            if key == QtCore.Qt.Key.Key_Down:
                self._list.move_selection(1)
                self._scroll.ensureVisible(0, self._list.hovered_index * 32 + 16, 0, 32)
                return
            if key == QtCore.Qt.Key.Key_Up:
                self._list.move_selection(-1)
                self._scroll.ensureVisible(0, self._list.hovered_index * 32 + 16, 0, 32)
                return
            if key in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter, QtCore.Qt.Key.Key_Space):
                self._select_and_close(self._list.hovered_index)
                return
        super().keyPressEvent(event)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        super().hideEvent(event)
        self.closed.emit()


class StyledComboBox(QtWidgets.QComboBox):
    """Compact dropdown with animated rotating chevron & floating gliding-pill menu popup."""

    def __init__(
        self,
        parent: QtWidgets.QWidget | None = None,
        *,
        min_width: int = 112,
        max_width: int = 230,
    ) -> None:
        super().__init__(parent)
        self.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.setMinimumWidth(min_width)
        self.setMaximumWidth(max_width)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Maximum, QtWidgets.QSizePolicy.Policy.Fixed)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self._hovered = False
        self._chevron_angle = 0.0
        self._popup: _AnimatedDropdownPopup | None = None
        self._last_popup_closed = 0.0
        self._chev_anim = QtCore.QPropertyAnimation(self, b"chevronAngle", self)
        self._chev_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._chev_anim.setDuration(150)

    def _get_chevron(self) -> float:
        return self._chevron_angle

    def _set_chevron(self, deg: float) -> None:
        self._chevron_angle = float(deg)
        self.update()

    chevronAngle = QtCore.Property(float, _get_chevron, _set_chevron)

    def _animate_chevron(self, open_state: bool) -> None:
        target = 180.0 if open_state else 0.0
        app = QtWidgets.QApplication.instance()
        reduced = app is not None and bool(app.property("slider_reduce_motion"))
        if reduced:
            self._chev_anim.stop()
            self._chevron_angle = target
            self.update()
            return
        self._chev_anim.stop()
        self._chev_anim.setStartValue(self._chevron_angle)
        self._chev_anim.setEndValue(target)
        self._chev_anim.start()

    def isPopupVisible(self) -> bool:
        return self._popup is not None and self._popup.isVisible()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            event.accept()
            if self.isPopupVisible():
                self.hidePopup()
            else:
                self.showPopup()
            return
        super().mousePressEvent(event)

    def showPopup(self) -> None:
        if self.count() <= 0:
            return
        if time.monotonic() - self._last_popup_closed < 0.12:
            return
        if self._popup is None:
            self._popup = _AnimatedDropdownPopup(self)
            self._popup.itemSelected.connect(self._on_popup_selected)
            self._popup.closed.connect(self._on_popup_closed)
        self._animate_chevron(True)
        self._popup.show_for(self)

    def hidePopup(self) -> None:
        if self._popup is not None and self._popup.isVisible():
            self._popup.close()
        else:
            super().hidePopup()

    def _on_popup_selected(self, idx: int) -> None:
        if 0 <= idx < self.count():
            self.setCurrentIndex(idx)
            self.activated.emit(idx)

    def _on_popup_closed(self) -> None:
        self._last_popup_closed = time.monotonic()
        self._animate_chevron(False)

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        fg = self.palette().color(QtGui.QPalette.ColorRole.Text)
        if not self.isEnabled():
            fg.setAlpha(110)
        elif not self._hovered and not self.isPopupVisible():
            fg.setAlpha(190)
        pen = QtGui.QPen(fg, 1.7)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        cx = self.width() - 14.0
        cy = self.height() / 2.0 + 0.5
        painter.save()
        painter.translate(cx, cy)
        painter.rotate(self._chevron_angle)
        painter.drawPolyline(
            QtGui.QPolygonF(
                [
                    QtCore.QPointF(-4.0, -2.0),
                    QtCore.QPointF(0.0, 2.2),
                    QtCore.QPointF(4.0, -2.0),
                ]
            )
        )
        painter.restore()
        painter.end()


class TogglePillButton(QtWidgets.QPushButton):
    """Checkable pill button that illuminates in accent blue when active (for short toggles)."""

    def __init__(
        self,
        text: str = "",
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self.setObjectName("TogglePillBtn")
        self.setCheckable(True)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(34)


class AnimatedCheckBox(QtWidgets.QCheckBox):
    """QCheckBox with smooth hover border highlight and animated fill + crisp checkmark."""

    def __init__(
        self,
        text: str = "",
        parent: QtWidgets.QWidget | None = None,
        *,
        motion: MotionConfig | None = None,
    ) -> None:
        super().__init__(text, parent)
        self._motion = motion or MotionConfig()
        self._hover_val = 0.0
        self._check_val = 1.0 if self.isChecked() else 0.0
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

        self._hover_anim = QtCore.QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._check_anim = QtCore.QPropertyAnimation(self, b"checkProgress", self)
        self._check_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate_check)

    def _get_hover(self) -> float:
        return self._hover_val

    def _set_hover(self, v: float) -> None:
        self._hover_val = float(v)
        self.update()

    hoverProgress = QtCore.Property(float, _get_hover, _set_hover)

    def _get_check(self) -> float:
        return self._check_val

    def _set_check(self, v: float) -> None:
        self._check_val = float(v)
        self.update()

    checkProgress = QtCore.Property(float, _get_check, _set_check)

    def _animate_check(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        dur = self._motion.duration(160)
        if dur <= 0:
            self._check_anim.stop()
            self._check_val = target
            self.update()
            return
        self._check_anim.stop()
        self._check_anim.setDuration(dur)
        self._check_anim.setStartValue(self._check_val)
        self._check_anim.setEndValue(target)
        self._check_anim.start()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        dur = self._motion.duration(120)
        if dur <= 0:
            self._hover_val = 1.0
            self.update()
        else:
            self._hover_anim.stop()
            self._hover_anim.setDuration(dur)
            self._hover_anim.setStartValue(self._hover_val)
            self._hover_anim.setEndValue(1.0)
            self._hover_anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        dur = self._motion.duration(130)
        if dur <= 0:
            self._hover_val = 0.0
            self.update()
        else:
            self._hover_anim.stop()
            self._hover_anim.setDuration(dur)
            self._hover_anim.setStartValue(self._hover_val)
            self._hover_anim.setEndValue(0.0)
            self._hover_anim.start()
        super().leaveEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        accent = pal.color(QtGui.QPalette.ColorRole.Highlight)
        bg_well = pal.color(QtGui.QPalette.ColorRole.Base)
        text_col = pal.color(QtGui.QPalette.ColorRole.Text)
        check_fg = pal.color(QtGui.QPalette.ColorRole.HighlightedText)
        if not self.isEnabled():
            text_col.setAlpha(120)

        box_size = 18.0
        y = (self.height() - box_size) / 2.0
        rect = QtCore.QRectF(1.0, y, box_size, box_size)

        # Hover halo
        if self._hover_val > 0.01 and self.isEnabled():
            halo = QtGui.QColor(accent)
            halo.setAlphaF(0.18 * self._hover_val)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            painter.drawRoundedRect(rect.adjusted(-2.5, -2.5, 2.5, 2.5), 7.0, 7.0)

        # Base box
        border_col = QtGui.QColor(
            accent if (self._check_val > 0.2 or self._hover_val > 0.2) else text_col
        )
        if self._check_val <= 0.2 and self._hover_val <= 0.2:
            border_col.setAlpha(95)
        painter.setPen(QtGui.QPen(border_col, 1.4))
        painter.setBrush(bg_well)
        painter.drawRoundedRect(rect, 5.0, 5.0)

        # Animated check fill + crisp checkmark
        if self._check_val > 0.01:
            fill = QtGui.QColor(accent)
            fill.setAlphaF(self._check_val)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            inset = (1.0 - self._check_val) * 3.0
            painter.drawRoundedRect(rect.adjusted(inset, inset, -inset, -inset), 4.5, 4.5)

            if self._check_val > 0.35:
                pen = QtGui.QPen(check_fg, 2.0)
                pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                cx, cy = rect.left(), rect.top()
                painter.drawPolyline(
                    QtGui.QPolygonF(
                        [
                            QtCore.QPointF(cx + 4.5, cy + 9.4),
                            QtCore.QPointF(cx + 7.8, cy + 12.6),
                            QtCore.QPointF(cx + 13.6, cy + 5.8),
                        ]
                    )
                )

        # Label text (unescaping Qt && display convention)
        display_text = self.text().replace("&&", "&")
        painter.setPen(text_col)
        text_rect = QtCore.QRectF(
            box_size + 9.0, 0.0, max(10.0, self.width() - box_size - 10.0), self.height()
        )
        painter.drawText(
            text_rect,
            int(QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft),
            display_text,
        )
        painter.end()


class CardFrame(QtWidgets.QFrame):
    """Consistent 12px-radius hairline card container with optional header."""

    def __init__(
        self,
        title: str = "",
        subtitle: str = "",
        *,
        subcard: bool = False,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SubCard" if subcard else "Card")
        self.body_layout = QtWidgets.QVBoxLayout(self)
        self.body_layout.setContentsMargins(16, 14, 16, 14)
        self.body_layout.setSpacing(10)
        self.header_row: QtWidgets.QHBoxLayout | None = None
        if title:
            self.header_row = QtWidgets.QHBoxLayout()
            self.header_row.setSpacing(8)
            title_col = QtWidgets.QVBoxLayout()
            title_col.setSpacing(2)
            self.title_label = QtWidgets.QLabel(title, self)
            self.title_label.setObjectName("CardTitle")
            title_col.addWidget(self.title_label)
            if subtitle:
                self.subtitle_label = QtWidgets.QLabel(subtitle, self)
                self.subtitle_label.setObjectName("MutedLabel")
                self.subtitle_label.setWordWrap(True)
                title_col.addWidget(self.subtitle_label)
            self.header_row.addLayout(title_col, 1)
            self.body_layout.addLayout(self.header_row)


class ElidedLabel(QtWidgets.QLabel):
    """Single-line label that cleanly elides overflow text while keeping full tooltip."""

    def __init__(
        self,
        text: str = "",
        *,
        elide_mode: QtCore.Qt.TextElideMode = QtCore.Qt.TextElideMode.ElideMiddle,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._full_text = text
        self._elide_mode = elide_mode
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(40)
        self.setText(text)

    def fullText(self) -> str:
        return self._full_text

    def setText(self, text: str) -> None:
        self._full_text = text or ""
        self.setToolTip(self._full_text)
        self._apply_elision()

    def _apply_elision(self) -> None:
        metrics = QtGui.QFontMetrics(self.font())
        avail = max(32, self.width() - 4)
        elided = metrics.elidedText(self._full_text, self._elide_mode, avail)
        super().setText(elided)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._apply_elision()


class PillBadge(QtWidgets.QLabel):
    """Status pill badge with semantic tone styling (ok/warn/err/info/accent/neutral)."""

    def __init__(
        self,
        text: str,
        tokens: ThemeTokens,
        *,
        tone: str = "neutral",
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self.setObjectName("PillBadge")
        self._tone = tone
        self._tokens = tokens
        self.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Maximum, QtWidgets.QSizePolicy.Policy.Fixed)
        self.apply_tone(tone, tokens)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self.apply_tone(self._tone, tokens)

    def apply_tone(self, tone: str, tokens: ThemeTokens | None = None) -> None:
        self._tone = tone
        if tokens is not None:
            self._tokens = tokens
        t = self._tokens
        tones = {
            "ok": (t.ok_bg, t.ok_border, t.ok_text),
            "warn": (t.warn_bg, t.warn_border, t.warn_text),
            "err": (t.err_bg, t.err_border, t.err_text),
            "info": (t.info_bg, t.info_border, t.info_text),
            "accent": (t.accent_soft, t.accent_border, t.accent_text),
            "neutral": (t.surface_2, t.border, t.muted),
        }
        bg, bd, fg = tones.get(tone, tones["neutral"])
        self.setStyleSheet(
            f"QLabel#PillBadge {{ background: {bg}; border: 1px solid {bd}; color: {fg}; }}"
        )


class MetricTile(QtWidgets.QFrame):
    """Compact metric card with tabular monospace value and muted caption."""

    def __init__(self, label: str, value: str = "--", parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SubCard")
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(12, 9, 12, 9)
        lay.setSpacing(2)
        self.caption = QtWidgets.QLabel(label.upper(), self)
        self.caption.setObjectName("SectionEyebrow")
        self.value_lbl = QtWidgets.QLabel(value, self)
        self.value_lbl.setObjectName("MetricValue")
        self.sub_lbl = QtWidgets.QLabel("", self)
        self.sub_lbl.setObjectName("MutedLabel")
        self.sub_lbl.setVisible(False)
        lay.addWidget(self.caption)
        lay.addWidget(self.value_lbl)
        lay.addWidget(self.sub_lbl)

    def set_value(self, value: str, subtitle: str = "") -> None:
        self.value_lbl.setText(value)
        if subtitle:
            self.sub_lbl.setText(subtitle)
            self.sub_lbl.setVisible(True)
        else:
            self.sub_lbl.setVisible(False)


class EmptyStateWidget(QtWidgets.QFrame):
    """Calm centered empty state card replacing blank pitch-black tables or wells."""

    def __init__(
        self,
        icon_name: str,
        title: str,
        subtitle: str,
        tokens: ThemeTokens,
        *,
        action_label: str = "",
        on_action: Callable[[], None] | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("EmptyState")
        self._icon_name = icon_name
        self._tokens = tokens
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(20, 22, 20, 22)
        lay.setSpacing(6)
        lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

        self._icon_lbl = QtWidgets.QLabel(self)
        self._icon_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._icon_lbl.setPixmap(get_icon(icon_name, color=tokens.muted).pixmap(28, 28))
        lay.addWidget(self._icon_lbl)

        self.title_lbl = QtWidgets.QLabel(title, self)
        self.title_lbl.setObjectName("CardTitle")
        self.title_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.title_lbl)

        self.sub_lbl = QtWidgets.QLabel(subtitle, self)
        self.sub_lbl.setObjectName("MutedLabel")
        self.sub_lbl.setWordWrap(True)
        self.sub_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.sub_lbl.setMaximumWidth(420)
        lay.addWidget(self.sub_lbl)

        self.action_btn: QtWidgets.QPushButton | None = None
        if action_label and on_action is not None:
            btn = QtWidgets.QPushButton(qt_text(action_label), self)
            btn.setObjectName("ChipBtn")
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(on_action)
            lay.addSpacing(4)
            lay.addWidget(btn, 0, QtCore.Qt.AlignmentFlag.AlignCenter)
            self.action_btn = btn

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._icon_lbl.setPixmap(get_icon(self._icon_name, color=tokens.muted).pixmap(28, 28))


class FlowContainer(QtWidgets.QWidget):
    """Native QGridLayout-backed wrapping chip bar (zero custom QLayout C++ ownership risk)."""

    def __init__(
        self,
        parent: QtWidgets.QWidget | None = None,
        *,
        h_spacing: int = 6,
        v_spacing: int = 6,
    ) -> None:
        super().__init__(parent)
        self._h_space = h_spacing
        self._v_space = v_spacing
        self._widgets: list[QtWidgets.QWidget] = []
        self._last_layout_sig: tuple[int, ...] = ()
        self._grid = QtWidgets.QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(h_spacing)
        self._grid.setVerticalSpacing(v_spacing)
        self._grid.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)

    def add_widget(self, widget: QtWidgets.QWidget) -> None:
        self._widgets.append(widget)
        self._reflow(max(320, self.width() or 860))

    def _reflow(self, avail_w: int) -> None:
        if not self._widgets:
            return
        max_w = max(200, avail_w)
        rows: list[list[QtWidgets.QWidget]] = []
        cur_row: list[QtWidgets.QWidget] = []
        cur_x = 0
        for w in self._widgets:
            w_hint = max(44, w.sizeHint().width())
            if cur_row and cur_x + self._h_space + w_hint > max_w:
                rows.append(cur_row)
                cur_row = [w]
                cur_x = w_hint
            else:
                cur_x = w_hint if not cur_row else (cur_x + self._h_space + w_hint)
                cur_row.append(w)
        if cur_row:
            rows.append(cur_row)

        sig = tuple(len(r) for r in rows)
        if sig == self._last_layout_sig:
            return
        self._last_layout_sig = sig

        for w in self._widgets:
            self._grid.removeWidget(w)
        for r_idx, row_widgets in enumerate(rows):
            for c_idx, w in enumerate(row_widgets):
                self._grid.addWidget(w, r_idx, c_idx)
        row_h = max((w.sizeHint().height() for w in self._widgets), default=26)
        total_h = len(rows) * row_h + max(0, len(rows) - 1) * self._v_space + 2
        self.setFixedHeight(total_h)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._reflow(event.size().width())


class SegmentedControl(QtWidgets.QFrame):
    """Animated segmented pill selector supporting horizontal (auto-wrapping), compact, and vertical modes."""

    selectionChanged = QtCore.Signal(str)

    def __init__(
        self,
        options: Sequence[tuple[str, str]],
        motion: MotionConfig,
        tokens: ThemeTokens,
        parent: QtWidgets.QWidget | None = None,
        *,
        orientation: str = "horizontal",
        compact: bool = False,
        fit_content: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SubCard")
        self._orientation = "vertical" if orientation == "vertical" else "horizontal"
        self._compact = bool(compact)
        self._fit_content = bool(fit_content)
        self._btn_height = 28 if self._compact else 34
        if self._orientation == "vertical":
            self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
        elif self._compact or self._fit_content:
            self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Maximum, QtWidgets.QSizePolicy.Policy.Fixed)
        else:
            self.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed
            )
        self._motion = motion
        self._tokens = tokens
        self._buttons: dict[str, QtWidgets.QPushButton] = {}
        self._order: list[str] = []
        self._current_key = ""
        self._hover_key = ""
        self._hover_alpha = 0.0
        self._two_row = False
        self._thumb_x = 0.0
        self._thumb_y = 4.0
        self._thumb_w = 0.0
        self._thumb_h = float(self._btn_height)

        self._anim_group = QtCore.QParallelAnimationGroup(self)
        self._anim_x = QtCore.QPropertyAnimation(self, b"thumbX", self._anim_group)
        self._anim_x.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._anim_y = QtCore.QPropertyAnimation(self, b"thumbY", self._anim_group)
        self._anim_y.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._anim_w = QtCore.QPropertyAnimation(self, b"thumbW", self._anim_group)
        self._anim_w.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._anim_group.addAnimation(self._anim_x)
        self._anim_group.addAnimation(self._anim_y)
        self._anim_group.addAnimation(self._anim_w)

        self._hover_anim = QtCore.QPropertyAnimation(self, b"hoverAlpha", self)
        self._hover_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        self._grid = QtWidgets.QGridLayout(self)
        self._grid.setContentsMargins(4, 4, 4, 4)
        self._grid.setSpacing(3)
        for key, label in options:
            btn = QtWidgets.QPushButton(qt_text(label), self)
            btn.setProperty("noHoverAnim", True)
            btn.setToolTip(label)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Preferred
                if self._fit_content
                else QtWidgets.QSizePolicy.Policy.Expanding,
                QtWidgets.QSizePolicy.Policy.Fixed,
            )
            btn.setFixedHeight(self._btn_height)
            if self._compact:
                btn.setMinimumWidth(72)
            elif self._fit_content:
                fm = QtGui.QFontMetrics(btn.font())
                btn.setMinimumWidth(max(68, fm.horizontalAdvance(label) + 28))
            btn.setFlat(True)
            btn.installEventFilter(self)
            btn.clicked.connect(lambda _c=False, k=key: self.set_current(k, emit=True))
            self._buttons[key] = btn
            self._order.append(key)
        self._apply_grid_layout(two_row=False)
        if self._order:
            self.set_current(self._order[0], emit=False)

    def _get_hover_alpha(self) -> float:
        return self._hover_alpha

    def _set_hover_alpha(self, val: float) -> None:
        self._hover_alpha = float(val)
        self.update()

    hoverAlpha = QtCore.Property(float, _get_hover_alpha, _set_hover_alpha)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if isinstance(watched, QtWidgets.QPushButton):
            et = event.type()
            if et == QtCore.QEvent.Type.Enter:
                for k, b in self._buttons.items():
                    if b is watched and k != self._current_key:
                        self._hover_key = k
                        self._animate_hover(1.0)
                        break
            elif et == QtCore.QEvent.Type.Leave and self._buttons.get(self._hover_key) is watched:
                self._animate_hover(0.0)
        return bool(super().eventFilter(watched, event))

    def _animate_hover(self, target: float) -> None:
        dur = self._motion.duration(135)
        if dur <= 0:
            self._hover_anim.stop()
            self._hover_alpha = target
            if target <= 0.01:
                self._hover_key = ""
            self.update()
            return
        self._hover_anim.stop()
        self._hover_anim.setDuration(dur)
        self._hover_anim.setStartValue(self._hover_alpha)
        self._hover_anim.setEndValue(target)
        self._hover_anim.start()

    def set_orientation(self, orientation: str) -> None:
        want = "vertical" if orientation == "vertical" else "horizontal"
        if want == self._orientation:
            return
        self._orientation = want
        if want == "vertical":
            self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
            self.setMinimumWidth(108)
            self.setMaximumWidth(124)
        else:
            self.setMinimumWidth(0)
            self.setMaximumWidth(16777215)
            self.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed
            )
        self._apply_grid_layout(two_row=False)

    def _apply_grid_layout(self, *, two_row: bool) -> None:
        self._two_row = two_row and self._orientation == "horizontal"
        for k in self._order:
            self._grid.removeWidget(self._buttons[k])
        if self._orientation == "vertical":
            for i, k in enumerate(self._order):
                self._grid.addWidget(self._buttons[k], i, 0)
            total_h = 8 + len(self._order) * self._btn_height + max(0, len(self._order) - 1) * 3
            self.setFixedHeight(total_h)
            if self.minimumWidth() < 104:
                self.setMinimumWidth(108)
                self.setMaximumWidth(124)
        elif self._two_row and len(self._order) > 3:
            cols = (len(self._order) + 1) // 2
            for i, k in enumerate(self._order):
                self._grid.addWidget(self._buttons[k], i // cols, i % cols)
            self.setFixedHeight(8 + 2 * self._btn_height + 3)
        else:
            for i, k in enumerate(self._order):
                self._grid.addWidget(self._buttons[k], 0, i)
            self.setFixedHeight(8 + self._btn_height)
        QtCore.QTimer.singleShot(0, self._snap)

    def _get_thumb_x(self) -> float:
        return self._thumb_x

    def _set_thumb_x(self, val: float) -> None:
        self._thumb_x = float(val)
        self.update()

    thumbX = QtCore.Property(float, _get_thumb_x, _set_thumb_x)

    def _get_thumb_y(self) -> float:
        return self._thumb_y

    def _set_thumb_y(self, val: float) -> None:
        self._thumb_y = float(val)
        self.update()

    thumbY = QtCore.Property(float, _get_thumb_y, _set_thumb_y)

    def _get_thumb_w(self) -> float:
        return self._thumb_w

    def _set_thumb_w(self, val: float) -> None:
        self._thumb_w = float(val)
        self.update()

    thumbW = QtCore.Property(float, _get_thumb_w, _set_thumb_w)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._refresh_button_colors()
        self.update()

    def current_key(self) -> str:
        return self._current_key

    def _refresh_button_colors(self) -> None:
        pad = "2px 8px" if self._compact else ("2px 14px" if self._fit_content else "2px 10px")
        align = (
            "text-align: left; padding: 2px 10px;"
            if self._orientation == "vertical"
            else f"padding: {pad};"
        )
        for k, btn in self._buttons.items():
            fg = self._tokens.text_on_accent if k == self._current_key else self._tokens.muted
            btn.setStyleSheet(
                f"QPushButton {{ background: transparent; border: none; {align} "
                f"font-size: 13px; font-weight: 600; min-height: 0px; color: {fg}; }}"
            )

    def set_current(self, key: str, *, emit: bool = False) -> None:
        if key not in self._buttons:
            return
        changed = key != self._current_key
        self._current_key = key
        self._refresh_button_colors()
        btn = self._buttons[key]
        target_x = float(btn.x())
        target_y = float(btn.y())
        target_w = float(max(24, btn.width()))
        self._thumb_h = float(max(22, btn.height()))
        dur = self._motion.duration(180)
        if dur <= 0 or (target_x <= 0.0 and target_y <= 0.0):
            self._anim_group.stop()
            self._thumb_x = target_x
            self._thumb_y = target_y
            self._thumb_w = target_w
            self.update()
        else:
            self._anim_group.stop()
            self._anim_x.setDuration(dur)
            self._anim_x.setStartValue(self._thumb_x if self._thumb_x > 0 else target_x)
            self._anim_x.setEndValue(target_x)
            self._anim_y.setDuration(dur)
            self._anim_y.setStartValue(self._thumb_y if self._thumb_y > 0 else target_y)
            self._anim_y.setEndValue(target_y)
            self._anim_w.setDuration(dur)
            self._anim_w.setStartValue(self._thumb_w if self._thumb_w > 0 else target_w)
            self._anim_w.setEndValue(target_w)
            self._anim_group.start()
        if emit and changed:
            self.selectionChanged.emit(key)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._orientation == "horizontal" and not self._compact and not self._fit_content:
            want_two = len(self._order) > 3 and event.size().width() < 410
            if want_two != self._two_row:
                self._apply_grid_layout(two_row=want_two)
                return
        self._snap()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        self._refresh_button_colors()
        QtCore.QTimer.singleShot(0, self._snap)

    def _snap(self) -> None:
        btn = self._buttons.get(self._current_key)
        if btn is not None:
            self._thumb_x = float(btn.x())
            self._thumb_y = float(btn.y())
            self._thumb_w = float(max(24, btn.width()))
            self._thumb_h = float(max(22, btn.height()))
            self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        if self._hover_key and self._hover_key != self._current_key and self._hover_alpha > 0.01:
            hbtn = self._buttons.get(self._hover_key)
            if hbtn is not None:
                hcol = parse_qcolor(self._tokens.surface_2, QtGui)
                hcol.setAlphaF(min(1.0, 0.85 * self._hover_alpha))
                painter.setBrush(hcol)
                painter.drawRoundedRect(
                    QtCore.QRectF(hbtn.x(), hbtn.y(), max(20, hbtn.width()), max(20, hbtn.height())),
                    7.0,
                    7.0,
                )
        btn = self._buttons.get(self._current_key)
        if btn is not None:
            x = self._thumb_x if self._thumb_x > 0 else float(btn.x())
            y = self._thumb_y if self._thumb_y > 0 else float(btn.y())
            w = self._thumb_w if self._thumb_w > 0 else float(max(24, btn.width()))
            h = self._thumb_h if self._thumb_h > 0 else float(max(22, btn.height()))
            painter.setBrush(parse_qcolor(self._tokens.accent, QtGui))
            painter.drawRoundedRect(QtCore.QRectF(x, y, w, h), 7.0, 7.0)
        painter.end()


class SegmentedTabsAdapter:
    """QTabWidget-compatible adapter over SegmentedControl + AnimatedStackedWidget."""

    def __init__(
        self,
        seg: SegmentedControl,
        stack: AnimatedStackedWidget,
        keys: list[str],
        labels: list[str],
    ) -> None:
        self._seg = seg
        self._stack = stack
        self._keys = keys
        self._labels = labels

    def count(self) -> int:
        return int(self._stack.count())

    def tabText(self, index: int) -> str:
        if 0 <= index < len(self._labels):
            return self._labels[index]
        return ""

    def currentIndex(self) -> int:
        return int(self._stack.currentIndex())

    def setCurrentIndex(self, index: int) -> None:
        if 0 <= index < len(self._keys):
            self._seg.set_current(self._keys[index], emit=False)
            self._stack.setCurrentIndexAnimated(index)

    def widget(self, index: int) -> QtWidgets.QWidget | None:
        return self._stack.widget(index)


def confirm_danger(
    parent: QtWidgets.QWidget,
    title: str,
    body: str,
    *,
    confirm_label: str = "Confirm",
    danger: bool = True,
) -> bool:
    """Show our polished custom animated confirmation modal."""
    dlg = ConfirmDialog(parent, title, body, confirm_label=confirm_label, danger=danger)
    return bool(dlg.exec() == int(QtWidgets.QDialog.DialogCode.Accepted))
