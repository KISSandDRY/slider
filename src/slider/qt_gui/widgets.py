"""Reusable styled Qt 6 cockpit widgets (cards, StyledComboBox, AnimatedCheckBox, responsive SegmentedControl)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import time
from typing import Any, cast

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
    """QMenu subclass with clean Wayland-safe geometry (never clips items on show)."""

    def __init__(self, title: str = "", parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(title, parent)

    def addMenu(self, *args: Any, **kwargs: Any) -> Any:
        if len(args) == 1 and not kwargs and isinstance(args[0], str):
            sub = AnimatedMenu(args[0], self)
            super().addMenu(sub)
            return sub
        return super().addMenu(*args, **kwargs)


class _MenuPopupList(QtWidgets.QWidget):
    """Painted menu option list with gliding hover pill, checkmarks, separators, and submenus."""

    actionActivated = QtCore.Signal(object)
    submenuHovered = QtCore.Signal(object, int)

    def __init__(
        self,
        actions: list[QtGui.QAction],
        *,
        tokens: ThemeTokens | None,
        reduced_motion: bool,
        font: QtGui.QFont,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._reduced = reduced_motion
        self.setFont(font)
        self.setMouseTracking(True)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

        fm = QtGui.QFontMetrics(font)
        self._item_h = max(34, fm.height() + 14)
        self._sep_h = 11
        self._pad_v = 6
        self._rows: list[tuple[QtGui.QAction, int, int]] = []

        # Filter invisible actions and collapse redundant leading/trailing/adjacent separators
        visible: list[QtGui.QAction] = []
        for act in actions:
            if not act.isVisible():
                continue
            if act.isSeparator() and (not visible or visible[-1].isSeparator()):
                continue
            visible.append(act)
        while visible and visible[-1].isSeparator():
            visible.pop()

        y = self._pad_v
        self._has_submenu = False
        self._has_checkable = False
        max_label_w = 0
        max_shortcut_w = 0
        for act in visible:
            h = self._sep_h if act.isSeparator() else self._item_h
            self._rows.append((act, y, h))
            y += h
            if not act.isSeparator():
                if act.menu() is not None:
                    self._has_submenu = True
                if act.isCheckable():
                    self._has_checkable = True
                lbl = act.text().replace("&&", "&")
                max_label_w = max(max_label_w, fm.horizontalAdvance(lbl))
                sc = act.shortcut().toString(QtGui.QKeySequence.SequenceFormat.NativeText)
                if sc:
                    max_shortcut_w = max(max_shortcut_w, fm.horizontalAdvance(sc))

        total_h = max(self._item_h + self._pad_v * 2, y + self._pad_v)
        extra_w = 48 + (22 if self._has_submenu else 0) + (20 if self._has_checkable else 0)
        if max_shortcut_w > 0:
            extra_w += max_shortcut_w + 24
        self._content_w = max(212, max_label_w + extra_w)
        self.setFixedHeight(total_h)

        self._hovered_idx = -1
        self._hover_y = float(self._pad_v)
        self._hover_h = float(self._item_h)
        self._hover_alpha = 0.0

        self._anim_y = QtCore.QPropertyAnimation(self, b"hoverY", self)
        self._anim_y.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._anim_y.setDuration(0 if reduced_motion else 115)

        self._anim_alpha = QtCore.QPropertyAnimation(self, b"hoverAlpha", self)
        self._anim_alpha.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._anim_alpha.setDuration(0 if reduced_motion else 115)

    @property
    def content_width(self) -> int:
        return self._content_w

    def _get_hover_y(self) -> float:
        return self._hover_y

    def _set_hover_y(self, val: float) -> None:
        self._hover_y = float(val)
        self.update()

    hoverY = QtCore.Property(float, _get_hover_y, _set_hover_y)

    def _get_hover_alpha(self) -> float:
        return self._hover_alpha

    def _set_hover_alpha(self, val: float) -> None:
        self._hover_alpha = float(val)
        self.update()

    hoverAlpha = QtCore.Property(float, _get_hover_alpha, _set_hover_alpha)

    def _is_selectable(self, idx: int) -> bool:
        if not (0 <= idx < len(self._rows)):
            return False
        act = self._rows[idx][0]
        return not act.isSeparator() and act.isEnabled()

    def _row_at(self, y_pos: float) -> int:
        for idx, (_act, ry, rh) in enumerate(self._rows):
            if ry <= y_pos < ry + rh:
                return idx
        return -1

    def hovered_action(self) -> tuple[QtGui.QAction | None, int]:
        if 0 <= self._hovered_idx < len(self._rows):
            act, ry, _rh = self._rows[self._hovered_idx]
            return act, ry
        return None, 0

    def set_hovered(self, idx: int, *, animate: bool = True, notify_submenu: bool = True) -> None:
        if idx >= 0 and not self._is_selectable(idx):
            idx = -1
        if idx == self._hovered_idx:
            return
        prev = self._hovered_idx
        self._hovered_idx = idx
        if idx < 0:
            self._animate_alpha(0.0, animate=animate)
            if notify_submenu:
                self.submenuHovered.emit(None, 0)
            return
        act, ry, rh = self._rows[idx]
        self._hover_h = float(rh)
        if prev < 0 or not animate or self._reduced:
            self._anim_y.stop()
            self._hover_y = float(ry)
            self.update()
        else:
            self._anim_y.stop()
            self._anim_y.setStartValue(self._hover_y)
            self._anim_y.setEndValue(float(ry))
            self._anim_y.start()
        self._animate_alpha(1.0, animate=animate)
        if notify_submenu:
            self.submenuHovered.emit(act if act.menu() is not None else None, ry)

    def _animate_alpha(self, target: float, *, animate: bool) -> None:
        if not animate or self._reduced:
            self._anim_alpha.stop()
            self._hover_alpha = target
            self.update()
            return
        self._anim_alpha.stop()
        self._anim_alpha.setStartValue(self._hover_alpha)
        self._anim_alpha.setEndValue(target)
        self._anim_alpha.start()

    def move_selection(self, delta: int) -> None:
        selectable = [i for i in range(len(self._rows)) if self._is_selectable(i)]
        if not selectable:
            return
        if self._hovered_idx not in selectable:
            nxt = selectable[0] if delta >= 0 else selectable[-1]
        else:
            pos = selectable.index(self._hovered_idx)
            nxt = selectable[(pos + delta) % len(selectable)]
        self.set_hovered(nxt, animate=True, notify_submenu=False)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        idx = self._row_at(event.position().y())
        self.set_hovered(idx, animate=True, notify_submenu=True)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        # Keep submenu parent highlighted if a submenu is open; otherwise fade hover pill out
        if (
            0 <= self._hovered_idx < len(self._rows)
            and self._rows[self._hovered_idx][0].menu() is not None
        ):
            super().leaveEvent(event)
            return
        self.set_hovered(-1, animate=True, notify_submenu=False)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            idx = self._row_at(event.position().y())
            if self._is_selectable(idx):
                act, ry, _rh = self._rows[idx]
                if act.menu() is not None:
                    self.submenuHovered.emit(act, ry)
                else:
                    self.actionActivated.emit(act)
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        w = float(self.width())
        if self._tokens is not None:
            accent = parse_qcolor(self._tokens.accent, QtGui)
            accent_soft = parse_qcolor(self._tokens.accent_soft, QtGui)
            accent_border = parse_qcolor(self._tokens.accent_border, QtGui)
            text_col = parse_qcolor(self._tokens.text, QtGui)
            muted_col = parse_qcolor(self._tokens.muted, QtGui)
            sep_col = parse_qcolor(self._tokens.border, QtGui)
        else:
            accent = pal.color(QtGui.QPalette.ColorRole.Highlight)
            accent_soft = QtGui.QColor(accent)
            accent_soft.setAlpha(46)
            accent_border = QtGui.QColor(accent)
            accent_border.setAlpha(110)
            text_col = pal.color(QtGui.QPalette.ColorRole.Text)
            muted_col = pal.color(QtGui.QPalette.ColorRole.PlaceholderText)
            sep_col = QtGui.QColor(text_col)
            sep_col.setAlpha(35)

        if self._hover_alpha > 0.01:
            bg = QtGui.QColor(accent_soft)
            bg.setAlphaF(min(1.0, bg.alphaF() * self._hover_alpha))
            bd = QtGui.QColor(accent_border)
            bd.setAlphaF(min(1.0, 0.45 * self._hover_alpha))
            painter.setPen(QtGui.QPen(bd, 1.0))
            painter.setBrush(bg)
            painter.drawRoundedRect(
                QtCore.QRectF(6.0, self._hover_y + 1.5, w - 12.0, self._hover_h - 3.0),
                7.0,
                7.0,
            )

        fm = QtGui.QFontMetrics(self.font())
        left_pad = 30.0 if self._has_checkable else 15.0
        right_pad = 28.0 if self._has_submenu else 15.0
        for idx, (act, ry, rh) in enumerate(self._rows):
            if act.isSeparator():
                sy = float(ry) + rh / 2.0
                painter.setPen(QtGui.QPen(sep_col, 1.0))
                painter.drawLine(QtCore.QPointF(10.0, sy), QtCore.QPointF(w - 10.0, sy))
                continue
            enabled = act.isEnabled()
            hovered = idx == self._hovered_idx
            fg = text_col if enabled else muted_col
            if hovered and enabled and self._tokens is not None:
                fg = parse_qcolor(self._tokens.text, QtGui)
            painter.setPen(fg)
            painter.setFont(self.font())
            label = act.text().replace("&&", "&")
            sc = act.shortcut().toString(QtGui.QKeySequence.SequenceFormat.NativeText)
            sc_w = fm.horizontalAdvance(sc) + 12.0 if sc else 0.0
            avail_w = max(24.0, w - left_pad - right_pad - sc_w)
            elided = fm.elidedText(label, QtCore.Qt.TextElideMode.ElideRight, int(avail_w))
            painter.drawText(
                QtCore.QRectF(left_pad, float(ry), avail_w, float(rh)),
                int(QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft),
                elided,
            )
            if sc:
                painter.setPen(muted_col)
                painter.drawText(
                    QtCore.QRectF(w - right_pad - sc_w, float(ry), sc_w, float(rh)),
                    int(QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignRight),
                    sc,
                )
            if act.isCheckable() and act.isChecked():
                pen = QtGui.QPen(accent, 1.9)
                pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                cx = 16.0
                cy = float(ry) + rh / 2.0
                painter.drawPolyline(
                    QtGui.QPolygonF(
                        [
                            QtCore.QPointF(cx - 3.6, cy + 0.4),
                            QtCore.QPointF(cx - 1.0, cy + 3.2),
                            QtCore.QPointF(cx + 4.2, cy - 2.8),
                        ]
                    )
                )
            if act.menu() is not None:
                pen = QtGui.QPen(muted_col if not hovered else text_col, 1.55)
                pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                cx = w - 16.0
                cy = float(ry) + rh / 2.0
                painter.drawPolyline(
                    QtGui.QPolygonF(
                        [
                            QtCore.QPointF(cx - 2.2, cy - 3.6),
                            QtCore.QPointF(cx + 1.8, cy),
                            QtCore.QPointF(cx - 2.2, cy + 3.6),
                        ]
                    )
                )
        painter.end()


class _AnimatedMenuOverlay(QtWidgets.QWidget):
    """In-window floating menu card with guaranteed top gap, zero cropping, and show/hide motion."""

    closed = QtCore.Signal()
    actionExecuted = QtCore.Signal()

    _SLIDE_PAD = 8

    def __init__(
        self,
        menu: QtWidgets.QMenu,
        host_window: QtWidgets.QWidget,
        *,
        tokens: ThemeTokens | None,
        reduced_motion: bool,
        font: QtGui.QFont,
        is_submenu: bool = False,
    ) -> None:
        super().__init__(host_window)
        self._menu = menu
        self._host = host_window
        self._tokens = tokens
        self._reduced = reduced_motion
        self._font = font
        self._is_submenu = is_submenu
        self._closing = False
        self._submenu_overlay: _AnimatedMenuOverlay | None = None
        self._submenu_action: QtGui.QAction | None = None
        self._all_submenus: list[_AnimatedMenuOverlay] = []
        self._anim_group: QtCore.QParallelAnimationGroup | None = None
        self._slide_dx = 0
        self._slide_dy = -7

        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._card = QtWidgets.QFrame(self)
        self._card.setObjectName("MenuPopupCard")
        card_lay = QtWidgets.QVBoxLayout(self._card)
        card_lay.setContentsMargins(1, 1, 1, 1)
        card_lay.setSpacing(0)

        self._scroll = QtWidgets.QScrollArea(self._card)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._scroll.viewport().setStyleSheet("background: transparent;")
        card_lay.addWidget(self._scroll)

        self._list = _MenuPopupList(
            menu.actions(),
            tokens=tokens,
            reduced_motion=reduced_motion,
            font=font,
            parent=self._scroll,
        )
        self._list.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._list.actionActivated.connect(self._on_action_clicked)
        self._list.submenuHovered.connect(self._on_submenu_hovered)
        self._scroll.setWidget(self._list)

        self._apply_card_style()

        self._sub_timer = QtCore.QTimer(self)
        self._sub_timer.setSingleShot(True)
        self._sub_timer.setInterval(95)
        self._pending_sub: tuple[QtGui.QAction | None, int] = (None, 0)
        self._sub_timer.timeout.connect(self._apply_pending_submenu)

    def _apply_card_style(self) -> None:
        if self._tokens is not None:
            bg = self._tokens.surface
            bd = self._tokens.border_strong
            bw = self._tokens.border_width
        else:
            pal = self._host.palette()
            bg = pal.color(QtGui.QPalette.ColorRole.Window).lighter(115).name()
            bd = pal.color(QtGui.QPalette.ColorRole.Mid).name()
            bw = 1
        self._card.setStyleSheet(
            f"QFrame#MenuPopupCard {{ background: {bg}; border: {bw}px solid {bd}; border-radius: 10px; }}"
        )

    def open_at(
        self,
        card_x: int,
        card_y: int,
        *,
        slide_dx: int = 0,
        slide_dy: int = -7,
    ) -> None:
        self._closing = False
        self._slide_dx = slide_dx
        self._slide_dy = slide_dy
        pad = self._SLIDE_PAD
        host_w = max(320, self._host.width())
        host_h = max(240, self._host.height())

        bw = self._tokens.border_width if self._tokens is not None else 1
        card_w = min(max(204, self._list.content_width + bw * 2 + 2), max(204, host_w - 20))
        clamped_x = max(8, min(card_x, host_w - card_w - 8))
        avail_h = max(80, host_h - card_y - 12)
        list_h = self._list.height()
        full_card_h = list_h + bw * 2 + 4
        card_h = min(full_card_h, avail_h)
        if card_y + card_h > host_h - 10:
            card_y = max(8, host_h - card_h - 10)

        self._scroll.setVerticalScrollBarPolicy(
            QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if full_card_h > card_h
            else QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.setGeometry(clamped_x - pad, card_y - pad, card_w + pad * 2, card_h + pad * 2)
        self._card.setGeometry(pad, pad, card_w, card_h)
        self.show()
        self.raise_()

        if self._reduced:
            self._card.setGraphicsEffect(cast(Any, None))
            return

        effect = QtWidgets.QGraphicsOpacityEffect(self._card)
        effect.setOpacity(0.0)
        self._card.setGraphicsEffect(effect)
        end_pos = QtCore.QPoint(pad, pad)
        start_pos = QtCore.QPoint(pad + slide_dx, pad + slide_dy)
        self._card.move(start_pos)

        grp = QtCore.QParallelAnimationGroup(self)
        fade = QtCore.QPropertyAnimation(effect, b"opacity", grp)
        fade.setDuration(145)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        fade.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        slide = QtCore.QPropertyAnimation(self._card, b"pos", grp)
        slide.setDuration(145)
        slide.setStartValue(start_pos)
        slide.setEndValue(end_pos)
        slide.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        grp.addAnimation(fade)
        grp.addAnimation(slide)

        def _on_shown() -> None:
            if not self._closing:
                self._card.setGraphicsEffect(cast(Any, None))

        grp.finished.connect(_on_shown)
        self._anim_group = grp
        grp.start()

    def close_animated(
        self, *, animate: bool = True, callback: Callable[[], None] | None = None
    ) -> None:
        if self._closing:
            return
        self._closing = True
        self._sub_timer.stop()
        self._pending_sub = (None, 0)
        self._submenu_overlay = None
        self._submenu_action = None
        for sub in list(self._all_submenus):
            sub.close_animated(animate=animate)
        self._all_submenus.clear()

        if self._anim_group is not None:
            self._anim_group.stop()
            self._anim_group = None

        if not animate or self._reduced or not self.isVisible():
            self.hide()
            self.closed.emit()
            if callback is not None:
                callback()
            self.deleteLater()
            return

        pad = self._SLIDE_PAD
        effect = QtWidgets.QGraphicsOpacityEffect(self._card)
        effect.setOpacity(1.0)
        self._card.setGraphicsEffect(effect)
        start_pos = self._card.pos()
        end_pos = QtCore.QPoint(pad + self._slide_dx, pad + self._slide_dy)

        grp = QtCore.QParallelAnimationGroup(self)
        fade = QtCore.QPropertyAnimation(effect, b"opacity", grp)
        fade.setDuration(110)
        fade.setStartValue(1.0)
        fade.setEndValue(0.0)
        fade.setEasingCurve(QtCore.QEasingCurve.Type.InCubic)

        slide = QtCore.QPropertyAnimation(self._card, b"pos", grp)
        slide.setDuration(110)
        slide.setStartValue(start_pos)
        slide.setEndValue(end_pos)
        slide.setEasingCurve(QtCore.QEasingCurve.Type.InCubic)

        grp.addAnimation(fade)
        grp.addAnimation(slide)

        def _finish() -> None:
            self.hide()
            self.closed.emit()
            if callback is not None:
                callback()
            self.deleteLater()

        grp.finished.connect(_finish)
        self._anim_group = grp
        grp.start()

    def contains_global_pos(self, gpos: QtCore.QPoint) -> bool:
        local = self._card.mapFromGlobal(gpos)
        if self._card.rect().contains(local):
            return True
        return any(sub.isVisible() and sub.contains_global_pos(gpos) for sub in self._all_submenus)

    def _on_action_clicked(self, act: QtGui.QAction) -> None:
        if act is None or not act.isEnabled():
            return
        self.actionExecuted.emit()
        self.close_animated(animate=True, callback=act.trigger)

    def _on_submenu_hovered(self, act: QtGui.QAction | None, row_y: int) -> None:
        self._pending_sub = (act, row_y)
        self._sub_timer.start()

    def _apply_pending_submenu(self) -> None:
        if self._closing:
            return
        act, row_y = self._pending_sub
        if act is self._submenu_action:
            return
        if self._submenu_overlay is not None:
            old = self._submenu_overlay
            self._submenu_overlay = None
            self._submenu_action = None
            old.close_animated(animate=True)
        if act is None or act.menu() is None:
            return
        sub_menu = act.menu()
        if not isinstance(sub_menu, QtWidgets.QMenu):
            return
        self._submenu_action = act
        sub = _AnimatedMenuOverlay(
            sub_menu,
            self._host,
            tokens=self._tokens,
            reduced_motion=self._reduced,
            font=self._font,
            is_submenu=True,
        )
        sub.closed.connect(lambda s=sub: self._on_submenu_closed(s))
        sub.actionExecuted.connect(lambda: self.close_animated(animate=True))
        self._submenu_overlay = sub
        self._all_submenus.append(sub)

        # Position 5px to the right of parent card (or 5px to the left if near right edge)
        card_top_left = self.pos() + self._card.pos()
        sub_w = sub._list.content_width
        right_x = card_top_left.x() + self._card.width() + 5
        if right_x + sub_w <= self._host.width() - 8:
            target_x = right_x
            sdx = -6
        else:
            target_x = max(8, card_top_left.x() - sub_w - 5)
            sdx = 6
        scroll_off = self._scroll.verticalScrollBar().value()
        target_y = card_top_left.y() + row_y - scroll_off - 4
        sub.open_at(target_x, target_y, slide_dx=sdx, slide_dy=0)

    def _on_submenu_closed(self, sub: _AnimatedMenuOverlay) -> None:
        if sub in self._all_submenus:
            self._all_submenus.remove(sub)
        if self._submenu_overlay is sub:
            self._submenu_overlay = None
            self._submenu_action = None

    def handle_key(self, key: int) -> bool:
        if self._submenu_overlay is not None and self._submenu_overlay.isVisible():
            if key == QtCore.Qt.Key.Key_Left:
                sub = self._submenu_overlay
                self._submenu_overlay = None
                self._submenu_action = None
                sub.close_animated(animate=True)
                return True
            if self._submenu_overlay.handle_key(key):
                return True
        if key == QtCore.Qt.Key.Key_Down:
            self._list.move_selection(1)
            return True
        if key == QtCore.Qt.Key.Key_Up:
            self._list.move_selection(-1)
            return True
        if key in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter, QtCore.Qt.Key.Key_Right):
            act, ry = self._list.hovered_action()
            if act is not None:
                if act.menu() is not None:
                    self._pending_sub = (act, ry)
                    self._apply_pending_submenu()
                    return True
                if key != QtCore.Qt.Key.Key_Right:
                    self._on_action_clicked(act)
                    return True
        return False


class AnimatedMenuBar(QtWidgets.QMenuBar):
    """Top QMenuBar with gliding hover pill, floating gapped animated menus, and drag-to-move."""

    MENU_GAP_PX = 6

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self._tokens: ThemeTokens | None = None
        self._hovered_action: QtGui.QAction | None = None
        self._open_action: QtGui.QAction | None = None
        self._overlay: _AnimatedMenuOverlay | None = None
        self._app_filter_installed = False

        self._hover_x = 0.0
        self._hover_w = 0.0
        self._hover_alpha = 0.0

        self._anim_x = QtCore.QPropertyAnimation(self, b"hoverX", self)
        self._anim_x.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._anim_w = QtCore.QPropertyAnimation(self, b"hoverW", self)
        self._anim_w.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._anim_alpha = QtCore.QPropertyAnimation(self, b"hoverAlpha", self)
        self._anim_alpha.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        self._move_group = QtCore.QParallelAnimationGroup(self)
        self._move_group.addAnimation(self._anim_x)
        self._move_group.addAnimation(self._anim_w)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        if self._overlay is not None and self._overlay.isVisible():
            self._overlay._tokens = tokens
            self._overlay._list._tokens = tokens
            self._overlay._apply_card_style()
            self._overlay.update()
        self.update()

    def _is_reduced_motion(self) -> bool:
        app = QtWidgets.QApplication.instance()
        return app is not None and bool(app.property("slider_reduce_motion"))

    def _get_hover_x(self) -> float:
        return self._hover_x

    def _set_hover_x(self, val: float) -> None:
        self._hover_x = float(val)
        self.update()

    hoverX = QtCore.Property(float, _get_hover_x, _set_hover_x)

    def _get_hover_w(self) -> float:
        return self._hover_w

    def _set_hover_w(self, val: float) -> None:
        self._hover_w = float(val)
        self.update()

    hoverW = QtCore.Property(float, _get_hover_w, _set_hover_w)

    def _get_hover_alpha(self) -> float:
        return self._hover_alpha

    def _set_hover_alpha(self, val: float) -> None:
        self._hover_alpha = float(val)
        self.update()

    hoverAlpha = QtCore.Property(float, _get_hover_alpha, _set_hover_alpha)

    def addMenu(self, *args: Any, **kwargs: Any) -> Any:
        if len(args) == 1 and not kwargs and isinstance(args[0], str):
            menu = AnimatedMenu(args[0], self)
            super().addMenu(menu)
            return menu
        return super().addMenu(*args, **kwargs)

    def clear(self) -> None:
        self.close_open_menu(animate=False)
        self._hovered_action = None
        self._hover_alpha = 0.0
        super().clear()

    def _visible_menu_actions(self) -> list[QtGui.QAction]:
        return [a for a in self.actions() if a.isVisible() and a.menu() is not None]

    def _animate_hover_to(self, act: QtGui.QAction | None) -> None:
        if act is self._hovered_action:
            return
        prev = self._hovered_action
        self._hovered_action = act
        reduced = self._is_reduced_motion()
        if act is None or not act.isVisible():
            self.setCursor(QtCore.Qt.CursorShape.ArrowCursor)
            if reduced:
                self._anim_alpha.stop()
                self._hover_alpha = 0.0
                self.update()
            else:
                self._anim_alpha.stop()
                self._anim_alpha.setDuration(130)
                self._anim_alpha.setStartValue(self._hover_alpha)
                self._anim_alpha.setEndValue(0.0)
                self._anim_alpha.start()
            return

        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        rect = self.actionGeometry(act)
        tx = float(rect.x())
        tw = float(max(24, rect.width()))
        if prev is None or self._hover_alpha < 0.05 or reduced:
            self._move_group.stop()
            self._hover_x = tx
            self._hover_w = tw
            if reduced:
                self._hover_alpha = 1.0
                self.update()
                return
        else:
            self._move_group.stop()
            self._anim_x.setDuration(135)
            self._anim_x.setStartValue(self._hover_x)
            self._anim_x.setEndValue(tx)
            self._anim_w.setDuration(135)
            self._anim_w.setStartValue(self._hover_w)
            self._anim_w.setEndValue(tw)
            self._move_group.start()

        self._anim_alpha.stop()
        self._anim_alpha.setDuration(130)
        self._anim_alpha.setStartValue(self._hover_alpha)
        self._anim_alpha.setEndValue(1.0)
        self._anim_alpha.start()

    def _install_app_filter(self) -> None:
        app = QtWidgets.QApplication.instance()
        if app is not None and not self._app_filter_installed:
            app.installEventFilter(self)
            self._app_filter_installed = True

    def _remove_app_filter(self) -> None:
        app = QtWidgets.QApplication.instance()
        if app is not None and self._app_filter_installed:
            app.removeEventFilter(self)
            self._app_filter_installed = False

    def open_menu_for_action(self, act: QtGui.QAction, *, animate: bool = True) -> None:
        menu = act.menu()
        win = self.window()
        if not isinstance(menu, QtWidgets.QMenu) or win is None:
            return
        if self._overlay is not None:
            old = self._overlay
            self._overlay = None
            old.close_animated(animate=False)

        self._open_action = act
        self.update()
        menu.aboutToShow.emit()

        overlay = _AnimatedMenuOverlay(
            menu,
            win,
            tokens=self._tokens,
            reduced_motion=self._is_reduced_motion() or not animate,
            font=self.font(),
        )
        overlay.closed.connect(lambda o=overlay: self._on_overlay_closed(o))
        self._overlay = overlay
        self._install_app_filter()

        rect = self.actionGeometry(act)
        anchor = self.mapTo(win, QtCore.QPoint(rect.left(), self.height() + self.MENU_GAP_PX))
        overlay.open_at(anchor.x(), anchor.y(), slide_dx=0, slide_dy=-7)

    def close_open_menu(self, *, animate: bool = True) -> None:
        self._open_action = None
        self._remove_app_filter()
        if self._overlay is not None:
            ov = self._overlay
            self._overlay = None
            ov.close_animated(animate=animate)
        self.update()

    def _on_overlay_closed(self, overlay: _AnimatedMenuOverlay) -> None:
        if self._overlay is overlay:
            self._overlay = None
            self._open_action = None
            self._remove_app_filter()
            self.update()

    def _switch_menu_by(self, delta: int) -> None:
        visible = self._visible_menu_actions()
        if not visible or self._open_action not in visible:
            return
        nxt = visible[(visible.index(self._open_action) + delta) % len(visible)]
        self._animate_hover_to(nxt)
        self.open_menu_for_action(nxt, animate=True)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if self._overlay is None or not self._overlay.isVisible():
            return bool(super().eventFilter(watched, event))
        et = event.type()
        if et == QtCore.QEvent.Type.MouseButtonPress and isinstance(event, QtGui.QMouseEvent):
            gpos = event.globalPosition().toPoint()
            if self._overlay.contains_global_pos(gpos):
                return False
            bar_local = self.mapFromGlobal(gpos)
            if self.rect().contains(bar_local) and self.actionAt(bar_local) is not None:
                return False
            self.close_open_menu(animate=True)
            return False
        if et == QtCore.QEvent.Type.KeyPress and isinstance(event, QtGui.QKeyEvent):
            key = event.key()
            if key == QtCore.Qt.Key.Key_Escape:
                if self._overlay._submenu_overlay is not None:
                    sub = self._overlay._submenu_overlay
                    self._overlay._submenu_overlay = None
                    self._overlay._submenu_action = None
                    sub.close_animated(animate=True)
                else:
                    self.close_open_menu(animate=True)
                return True
            if self._overlay.handle_key(key):
                return True
            if key == QtCore.Qt.Key.Key_Right:
                self._switch_menu_by(1)
                return True
            if key == QtCore.Qt.Key.Key_Left:
                self._switch_menu_by(-1)
                return True
        if (
            et in (QtCore.QEvent.Type.WindowDeactivate, QtCore.QEvent.Type.Resize)
            and watched is self.window()
        ):
            self.close_open_menu(animate=False)
        return bool(super().eventFilter(watched, event))

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        act: QtGui.QAction | None = self.actionAt(event.position().toPoint())
        if act is not None and not act.isVisible():
            act = None
        self._animate_hover_to(act)
        if (
            self._open_action is not None
            and act is not None
            and act is not self._open_action
            and act.menu() is not None
        ):
            self.open_menu_for_action(act, animate=True)
        event.accept()

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._animate_hover_to(None)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            act = self.actionAt(event.position().toPoint())
            if act is not None and act.isVisible() and act.menu() is not None:
                if self._open_action is act and self._overlay is not None and self._overlay.isVisible():
                    self.close_open_menu(animate=True)
                else:
                    self.open_menu_for_action(act, animate=True)
                event.accept()
                return
            if act is None:
                self.close_open_menu(animate=True)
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

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        if self._tokens is not None:
            bar_bg = parse_qcolor(self._tokens.nav_bg, QtGui)
            border_col = parse_qcolor(self._tokens.border, QtGui)
            hover_col = parse_qcolor(self._tokens.surface_2, QtGui)
            active_bg = parse_qcolor(self._tokens.accent_soft, QtGui)
            active_bd = parse_qcolor(self._tokens.accent_border, QtGui)
            text_col = parse_qcolor(self._tokens.text, QtGui)
            accent_text = parse_qcolor(self._tokens.accent_text, QtGui)
        else:
            bar_bg = pal.color(QtGui.QPalette.ColorRole.Window)
            border_col = pal.color(QtGui.QPalette.ColorRole.Mid)
            hover_col = pal.color(QtGui.QPalette.ColorRole.Button)
            active_bg = QtGui.QColor(pal.color(QtGui.QPalette.ColorRole.Highlight))
            active_bg.setAlpha(45)
            active_bd = pal.color(QtGui.QPalette.ColorRole.Highlight)
            text_col = pal.color(QtGui.QPalette.ColorRole.Text)
            accent_text = pal.color(QtGui.QPalette.ColorRole.Highlight)

        painter.fillRect(self.rect(), bar_bg)
        painter.setPen(QtGui.QPen(border_col, 1.0))
        painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)

        # Gliding hover pill behind hovered menu bar item
        if self._hover_alpha > 0.01 and self._hover_w > 4.0:
            hc = QtGui.QColor(hover_col)
            hc.setAlphaF(min(1.0, 0.92 * self._hover_alpha))
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(hc)
            painter.drawRoundedRect(
                QtCore.QRectF(self._hover_x, 3.0, self._hover_w, max(16.0, self.height() - 7.0)),
                6.5,
                6.5,
            )

        # Active pill behind currently open menu bar item
        if self._open_action is not None and self._open_action.isVisible():
            orect = self.actionGeometry(self._open_action)
            if orect.isValid():
                bd = QtGui.QColor(active_bd)
                bd.setAlphaF(0.45)
                painter.setPen(QtGui.QPen(bd, 1.0))
                painter.setBrush(active_bg)
                painter.drawRoundedRect(
                    QtCore.QRectF(
                        float(orect.x()),
                        3.0,
                        float(orect.width()),
                        max(16.0, self.height() - 7.0),
                    ),
                    6.5,
                    6.5,
                )

        font = QtGui.QFont(self.font())
        if font.pixelSize() > 11:
            font.setPixelSize(font.pixelSize() - 1)
        font.setWeight(QtGui.QFont.Weight.DemiBold)
        painter.setFont(font)
        for act in self.actions():
            if not act.isVisible():
                continue
            rect = self.actionGeometry(act)
            if not rect.isValid():
                continue
            is_open = act is self._open_action
            painter.setPen(accent_text if is_open else text_col)
            label = act.text().replace("&&", "&")
            painter.drawText(
                rect,
                int(QtCore.Qt.AlignmentFlag.AlignCenter),
                label,
            )
        painter.end()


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

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        """Ignore mouse-wheel/touchpad scroll so users never accidentally change dropdown values."""
        event.ignore()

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

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        """Ignore mouse-wheel/touchpad scroll so users never accidentally change dropdown values."""
        event.ignore()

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
        self.setMinimumHeight(36)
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

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        """Ignore mouse-wheel/touchpad scroll so users never accidentally change dropdown values."""
        event.ignore()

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


class HelpHintButton(QtWidgets.QPushButton):
    """Crisp circular '?' help badge with rounded surface background & hover/click popover."""

    def __init__(
        self,
        hint_text: str,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__("", parent)
        self._hint_text = hint_text
        self._hovered = False
        self.setObjectName("HelpHintBtn")
        self.setFixedSize(24, 24)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
        self.setCursor(QtCore.Qt.CursorShape.WhatsThisCursor)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.setToolTip(hint_text)
        self.clicked.connect(self._show_hint_popover)

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        pal = self.palette()
        r = QtCore.QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        if self._hovered:
            bg = QtGui.QColor(pal.color(QtGui.QPalette.ColorRole.Highlight))
            bg.setAlpha(48)
            bd = QtGui.QColor(pal.color(QtGui.QPalette.ColorRole.Highlight))
            bd.setAlpha(200)
            fg = QtGui.QColor(pal.color(QtGui.QPalette.ColorRole.Highlight)).lighter(135)
        else:
            bg = QtGui.QColor(pal.color(QtGui.QPalette.ColorRole.Button))
            bd = QtGui.QColor(pal.color(QtGui.QPalette.ColorRole.WindowText))
            bd.setAlpha(58)
            fg = QtGui.QColor(pal.color(QtGui.QPalette.ColorRole.WindowText))
            fg.setAlpha(185)
        p.setBrush(bg)
        p.setPen(QtGui.QPen(bd, 1.15))
        p.drawEllipse(r)
        f = QtGui.QFont(self.font())
        f.setPixelSize(12)
        f.setWeight(QtGui.QFont.Weight.Bold)
        p.setFont(f)
        p.setPen(fg)
        p.drawText(r, int(QtCore.Qt.AlignmentFlag.AlignCenter), "?")
        p.end()

    def _show_hint_popover(self) -> None:
        pos = self.mapToGlobal(QtCore.QPoint(self.width() // 2, self.height() + 4))
        QtWidgets.QToolTip.showText(pos, self._hint_text, self)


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
    """QCheckBox with smooth hover border/halo interpolation and springy popping checkmark."""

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
        self._pop_scale = 1.0 if self.isChecked() else 0.0
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

        self._hover_anim = QtCore.QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._check_anim = QtCore.QPropertyAnimation(self, b"checkProgress", self)
        self._check_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._pop_anim = QtCore.QPropertyAnimation(self, b"popScale", self)
        self._pop_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutBack)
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

    def _get_pop(self) -> float:
        return self._pop_scale

    def _set_pop(self, v: float) -> None:
        self._pop_scale = float(v)
        self.update()

    popScale = QtCore.Property(float, _get_pop, _set_pop)

    def _animate_check(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        dur = self._motion.duration(190 if checked else 140)
        if dur <= 0:
            self._check_anim.stop()
            self._pop_anim.stop()
            self._check_val = target
            self._pop_scale = target
            self.update()
            return
        self._check_anim.stop()
        self._check_anim.setDuration(dur)
        self._check_anim.setStartValue(self._check_val)
        self._check_anim.setEndValue(target)
        self._check_anim.start()

        self._pop_anim.stop()
        self._pop_anim.setEasingCurve(
            QtCore.QEasingCurve.Type.OutBack if checked else QtCore.QEasingCurve.Type.InCubic
        )
        self._pop_anim.setDuration(dur + (40 if checked else 0))
        self._pop_anim.setStartValue(0.35 if checked else self._pop_scale)
        self._pop_anim.setEndValue(1.0 if checked else 0.0)
        self._pop_anim.start()

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        """Ignore mouse-wheel/touchpad scroll so users never accidentally change dropdown values."""
        event.ignore()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        dur = self._motion.duration(140)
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
        dur = self._motion.duration(160)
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

    @staticmethod
    def _mix_color(a: QtGui.QColor, b: QtGui.QColor, t: float) -> QtGui.QColor:
        u = max(0.0, min(1.0, float(t)))
        return QtGui.QColor(
            round(a.red() + (b.red() - a.red()) * u),
            round(a.green() + (b.green() - a.green()) * u),
            round(a.blue() + (b.blue() - a.blue()) * u),
            round(a.alpha() + (b.alpha() - a.alpha()) * u),
        )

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
        rect = QtCore.QRectF(3.0, y, box_size, box_size)

        # Smooth unclipped hover halo + subtle fill tint
        if self._hover_val > 0.01 and self.isEnabled():
            halo = QtGui.QColor(accent)
            halo.setAlphaF(0.22 * self._hover_val)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            painter.drawRoundedRect(rect.adjusted(-2.5, -2.5, 2.5, 2.5), 7.0, 7.0)

        # Smoothly interpolated border & box fill
        idle_bd = QtGui.QColor(text_col)
        idle_bd.setAlpha(95)
        active_t = max(self._hover_val, self._check_val)
        border_col = self._mix_color(idle_bd, accent, active_t)
        box_fill = self._mix_color(bg_well, accent, 0.14 * self._hover_val)
        painter.setPen(QtGui.QPen(border_col, 1.45))
        painter.setBrush(box_fill)
        painter.drawRoundedRect(rect, 5.5, 5.5)

        # Animated check fill + springy popping two-segment checkmark
        if self._check_val > 0.01:
            fill = QtGui.QColor(accent)
            fill.setAlphaF(min(1.0, self._check_val))
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            inset = (1.0 - min(1.0, self._check_val)) * 3.5
            painter.drawRoundedRect(rect.adjusted(inset, inset, -inset, -inset), 5.0, 5.0)

            draw_t = max(0.0, min(1.0, (self._check_val - 0.12) / 0.88))
            pop = max(0.0, self._pop_scale)
            if draw_t > 0.02 and pop > 0.05:
                painter.save()
                center = rect.center()
                painter.translate(center)
                painter.scale(pop, pop)
                painter.translate(-center)
                pen = QtGui.QPen(check_fg, 2.15)
                pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                cx, cy = rect.left(), rect.top()
                p0 = QtCore.QPointF(cx + 4.3, cy + 9.4)
                p1 = QtCore.QPointF(cx + 7.7, cy + 12.7)
                p2 = QtCore.QPointF(cx + 13.8, cy + 5.7)
                seg1_t = min(1.0, draw_t / 0.42)
                mid1 = QtCore.QPointF(
                    p0.x() + (p1.x() - p0.x()) * seg1_t,
                    p0.y() + (p1.y() - p0.y()) * seg1_t,
                )
                pts = [p0, mid1]
                if draw_t > 0.42:
                    seg2_t = min(1.0, (draw_t - 0.42) / 0.58)
                    mid2 = QtCore.QPointF(
                        p1.x() + (p2.x() - p1.x()) * seg2_t,
                        p1.y() + (p2.y() - p1.y()) * seg2_t,
                    )
                    pts.append(mid2)
                painter.drawPolyline(QtGui.QPolygonF(pts))
                painter.restore()

        # Label text (unescaping Qt && display convention)
        display_text = self.text().replace("&&", "&")
        painter.setPen(text_col)
        text_rect = QtCore.QRectF(
            box_size + 11.0, 0.0, max(10.0, self.width() - box_size - 12.0), self.height()
        )
        painter.drawText(
            text_rect,
            int(QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft),
            display_text,
        )
        painter.end()


class ToggleSwitch(QtWidgets.QCheckBox):
    """Animated pill Toggle Switch (QCheckBox-compatible) with smooth thumb slide & hover glow."""

    _TRACK_W = 40.0
    _TRACK_H = 22.0
    _THUMB_D = 16.0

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
        self._thumb_pos = 1.0 if self.isChecked() else 0.0
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(28)

        self._hover_anim = QtCore.QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._thumb_anim = QtCore.QPropertyAnimation(self, b"thumbPos", self)
        self._thumb_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate_thumb)

    def _get_hover(self) -> float:
        return self._hover_val

    def _set_hover(self, v: float) -> None:
        self._hover_val = float(v)
        self.update()

    hoverProgress = QtCore.Property(float, _get_hover, _set_hover)

    def _get_thumb(self) -> float:
        return self._thumb_pos

    def _set_thumb(self, v: float) -> None:
        self._thumb_pos = float(v)
        self.update()

    thumbPos = QtCore.Property(float, _get_thumb, _set_thumb)

    def _animate_thumb(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        dur = self._motion.duration(180)
        self._thumb_anim.stop()
        if dur <= 0:
            self._thumb_pos = target
            self.update()
            return
        self._thumb_anim.setDuration(dur)
        self._thumb_anim.setStartValue(self._thumb_pos)
        self._thumb_anim.setEndValue(target)
        self._thumb_anim.start()

    def sizeHint(self) -> QtCore.QSize:
        fm = self.fontMetrics()
        label = self.text().replace("&&", "&")
        tw = fm.horizontalAdvance(label) + (14 if label else 0)
        return QtCore.QSize(int(self._TRACK_W + 8 + tw), max(28, fm.height() + 8))

    def hitButton(self, pos: QtCore.QPoint) -> bool:
        return bool(self.rect().contains(pos))

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        """Ignore mouse-wheel/touchpad scroll so users never accidentally change dropdown values."""
        event.ignore()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        dur = self._motion.duration(140)
        self._hover_anim.stop()
        if dur <= 0:
            self._hover_val = 1.0
            self.update()
        else:
            self._hover_anim.setDuration(dur)
            self._hover_anim.setStartValue(self._hover_val)
            self._hover_anim.setEndValue(1.0)
            self._hover_anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        dur = self._motion.duration(160)
        self._hover_anim.stop()
        if dur <= 0:
            self._hover_val = 0.0
            self.update()
        else:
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
        if not self.isEnabled():
            text_col.setAlpha(120)

        t = max(0.0, min(1.0, self._thumb_pos))
        track_y = (self.height() - self._TRACK_H) / 2.0
        track_rect = QtCore.QRectF(3.0, track_y, self._TRACK_W, self._TRACK_H)
        radius = self._TRACK_H / 2.0

        # Subtle hover halo around track
        if self._hover_val > 0.01 and self.isEnabled():
            halo = QtGui.QColor(accent)
            halo.setAlphaF(0.22 * self._hover_val)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            painter.drawRoundedRect(
                track_rect.adjusted(-2.5, -2.5, 2.5, 2.5), radius + 2.5, radius + 2.5
            )

        # Interpolated pill track fill + crisp border
        off_fill = AnimatedCheckBox._mix_color(bg_well, text_col, 0.10 + 0.06 * self._hover_val)
        track_fill = AnimatedCheckBox._mix_color(off_fill, accent, t)
        idle_bd = QtGui.QColor(text_col)
        idle_bd.setAlpha(90)
        border_col = AnimatedCheckBox._mix_color(idle_bd, accent, max(t, self._hover_val))
        painter.setPen(QtGui.QPen(border_col, 1.3))
        painter.setBrush(track_fill)
        painter.drawRoundedRect(track_rect, radius, radius)

        # Sliding circular thumb with subtle travel shadow
        pad = (self._TRACK_H - self._THUMB_D) / 2.0
        travel = self._TRACK_W - self._THUMB_D - (pad * 2.0)
        thumb_x = track_rect.left() + pad + (travel * t)
        thumb_y = track_rect.top() + pad
        thumb_rect = QtCore.QRectF(thumb_x, thumb_y, self._THUMB_D, self._THUMB_D)
        shadow = QtGui.QColor(0, 0, 0, 55)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(shadow)
        painter.drawEllipse(thumb_rect.translated(0.0, 1.0))

        thumb_col = (
            QtGui.QColor("#ffffff")
            if t > 0.35
            else AnimatedCheckBox._mix_color(
                QtGui.QColor("#cbd5e1"), QtGui.QColor("#ffffff"), 0.5 + 0.5 * self._hover_val
            )
        )
        if not self.isEnabled():
            thumb_col.setAlpha(150)
        painter.setBrush(thumb_col)
        painter.drawEllipse(thumb_rect)

        # Label text
        display_text = self.text().replace("&&", "&")
        if display_text:
            painter.setPen(text_col)
            text_x = track_rect.right() + 10.0
            text_rect = QtCore.QRectF(text_x, 0.0, max(10.0, self.width() - text_x - 2.0), self.height())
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
            "purple": (
                "rgba(168, 85, 247, 0.18)" if t.is_dark else "rgba(126, 34, 206, 0.11)",
                "rgba(192, 132, 252, 0.48)" if t.is_dark else "rgba(126, 34, 206, 0.38)",
                "#d8b4fe" if t.is_dark else "#6b21a8",
            ),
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
