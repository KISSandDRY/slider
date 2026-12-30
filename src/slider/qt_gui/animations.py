"""60fps native Qt 6 animation primitives with global Reduce-Animations support."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
import logging
import math
import sys
import time
from typing import Any, cast

from PySide6 import QtCore, QtGui, QtWidgets

from .icons import get_icon
from .theme import ThemeTokens, parse_qcolor

logger = logging.getLogger(__name__)


def _attach_anim(owner: Any, key: str, anim: Any) -> None:
    """Keep a strong reference to a Qt animation on its owning widget without mypy/B010 noise."""
    setattr(owner, key, anim)


def _clear_effect(widget: QtWidgets.QWidget) -> None:
    widget.setGraphicsEffect(cast(Any, None))


@dataclass(slots=True)
class MotionConfig:
    """Centralized motion configuration shared across all cockpit widgets."""

    reduce_motion: bool = False

    @property
    def is_reduced(self) -> bool:
        if self.reduce_motion:
            return True
        app = QtWidgets.QApplication.instance()
        return app is not None and bool(app.property("slider_reduce_motion"))

    def duration(self, ms: int) -> int:
        return 0 if self.is_reduced else max(0, ms)


def is_reduced_motion(motion: MotionConfig | None = None) -> bool:
    """Return True when global or local Reduce UI animations mode is active."""
    if motion is not None:
        return motion.is_reduced
    app = QtWidgets.QApplication.instance()
    return app is not None and bool(app.property("slider_reduce_motion"))


class _AnimatedNavButton(QtWidgets.QPushButton):
    """Custom-painted sidebar button keeping icon anchor fixed while fading label smoothly."""

    _ICON_ANCHOR_X = 13  # Centers 22px icon inside 48px collapsed button (64px rail - 16px margins)
    _ICON_SIZE = 22
    _LABEL_X = 44

    def __init__(
        self,
        label: str,
        icon: QtGui.QIcon,
        tokens: ThemeTokens,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__("", parent)
        self.setObjectName("NavItemBtn")
        self._label_text = str(label)
        self._tokens = tokens
        self._active = False
        self._label_opacity = 1.0
        self.setIcon(icon)
        self.setIconSize(QtCore.QSize(self._ICON_SIZE, self._ICON_SIZE))
        self.setMinimumHeight(40)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setProperty("active", False)
        self.setProperty("collapsed", False)

    def text(self) -> str:
        return self._label_text

    def setText(self, text: str) -> None:
        self._label_text = str(text).replace("&&", "&")
        self.update()

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def set_active(self, active: bool) -> None:
        want = bool(active)
        if want != self._active:
            self._active = want
            self.setProperty("active", want)
            self.update()

    def set_label_opacity(self, progress: float) -> None:
        # Ramp label opacity smoothly from 0 -> 1 over [0.10, 0.85] of width expansion
        p = max(0.0, min(1.0, float(progress)))
        alpha = max(0.0, min(1.0, (p - 0.10) / 0.75))
        if abs(alpha - self._label_opacity) > 0.005:
            self._label_opacity = alpha
            self.update()

    def sizeHint(self) -> QtCore.QSize:
        fm = QtGui.QFontMetrics(self.font())
        h = max(40, fm.height() + 18)
        return QtCore.QSize(max(48, self._LABEL_X + fm.horizontalAdvance(self._label_text) + 16), h)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)

        w = self.width()
        h = self.height()
        rtl = self.layoutDirection() == QtCore.Qt.LayoutDirection.RightToLeft

        # 1. Fixed-anchor icon (never teleports when rail collapses/expands)
        ic_sz = self._ICON_SIZE
        ic_x = (w - self._ICON_ANCHOR_X - ic_sz) if rtl else self._ICON_ANCHOR_X
        ic_y = (h - ic_sz) // 2
        icon = self.icon()
        if not icon.isNull():
            mode = QtGui.QIcon.Mode.Normal if self.isEnabled() else QtGui.QIcon.Mode.Disabled
            pm = icon.pixmap(QtCore.QSize(ic_sz, ic_sz), mode)
            p.drawPixmap(ic_x, ic_y, ic_sz, ic_sz, pm)

        # 2. Smoothly fading & clipped label text
        if self._label_opacity > 0.01 and self._label_text and w > self._LABEL_X + 6:
            p.save()
            if rtl:
                text_rect = QtCore.QRectF(10.0, 0.0, max(0.0, float(w - self._LABEL_X - 10)), float(h))
                align = QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignRight
            else:
                text_rect = QtCore.QRectF(
                    float(self._LABEL_X), 0.0, max(0.0, float(w - self._LABEL_X - 10)), float(h)
                )
                align = QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft
            p.setClipRect(text_rect)
            fg = parse_qcolor(
                self._tokens.text if self._active else self._tokens.muted,
                QtGui,
            )
            fg.setAlphaF(fg.alphaF() * self._label_opacity)
            p.setPen(fg)
            font = QtGui.QFont(self.font())
            font.setWeight(QtGui.QFont.Weight.Bold if self._active else QtGui.QFont.Weight.DemiBold)
            p.setFont(font)
            p.drawText(text_rect, int(align | QtCore.Qt.TextFlag.TextSingleLine), self._label_text)
            p.restore()
        p.end()


class AnimatedNavRail(QtWidgets.QFrame):
    """Collapsible sidebar navigation rail with fixed-anchor icons and smooth sliding active pill."""

    pageSelected = QtCore.Signal(str)

    def __init__(
        self,
        motion: MotionConfig,
        tokens: ThemeTokens,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("NavRail")
        self._expanded_width = 206
        self._collapsed_width = 64
        self._collapsed = False
        self.setFixedWidth(self._expanded_width)
        self._motion = motion
        self._tokens = tokens
        self._buttons: dict[str, _AnimatedNavButton] = {}
        self._labels: dict[str, str] = {}
        self._order: list[str] = []
        self._active_key = ""
        self._pill_y = 0.0
        self._pill_h = 38.0
        self._anim = QtCore.QPropertyAnimation(self, b"pillY", self)
        self._anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        self._width_anim = QtCore.QPropertyAnimation(self, b"railWidth", self)
        self._width_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        self._layout = QtWidgets.QVBoxLayout(self)
        self._layout.setContentsMargins(8, 12, 8, 12)
        self._layout.setSpacing(4)
        self._footer_spacer = QtWidgets.QSpacerItem(
            0, 0, QtWidgets.QSizePolicy.Policy.Minimum, QtWidgets.QSizePolicy.Policy.Expanding
        )
        self._layout.addItem(self._footer_spacer)

    def _get_pill_y(self) -> float:
        return self._pill_y

    def _set_pill_y(self, value: float) -> None:
        self._pill_y = float(value)
        self.update()

    pillY = QtCore.Property(float, _get_pill_y, _set_pill_y)

    def _sync_button_label_opacities(self, width_px: int) -> None:
        span = max(1, self._expanded_width - self._collapsed_width)
        progress = max(0.0, min(1.0, (width_px - self._collapsed_width) / float(span)))
        for btn in self._buttons.values():
            btn.set_label_opacity(progress)

    def _get_rail_width(self) -> int:
        return int(self.width())

    def _set_rail_width(self, value: int) -> None:
        clamped = max(self._collapsed_width, int(value))
        self.setFixedWidth(clamped)
        self._sync_button_label_opacities(clamped)
        self.update()

    railWidth = QtCore.Property(int, _get_rail_width, _set_rail_width)

    @property
    def is_collapsed(self) -> bool:
        return self._collapsed

    def set_expanded_width(self, width: int) -> None:
        self._expanded_width = max(164, int(width))
        if not self._collapsed:
            self.setFixedWidth(self._expanded_width)
            self._sync_button_label_opacities(self._expanded_width)

    def set_collapsed(self, collapsed: bool) -> None:
        want = bool(collapsed)
        if want == self._collapsed:
            return
        self._collapsed = want
        for k, btn in self._buttons.items():
            btn.setToolTip(self._labels[k] if want else "")
            btn.setProperty("collapsed", want)
        target_w = self._collapsed_width if want else self._expanded_width
        dur = self._motion.duration(200)
        if dur <= 0:
            self._width_anim.stop()
            self.setFixedWidth(target_w)
            self._sync_button_label_opacities(target_w)
            self.update()
        else:
            self._width_anim.stop()
            self._width_anim.setDuration(dur)
            self._width_anim.setStartValue(self.width())
            self._width_anim.setEndValue(target_w)
            self._width_anim.start()
        QtCore.QTimer.singleShot(0, self._snap_pill)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        for btn in self._buttons.values():
            btn.set_theme(tokens)
        self.update()

    def add_item(self, key: str, label: str, icon: QtGui.QIcon) -> QtWidgets.QPushButton:
        self._labels[key] = label
        btn = _AnimatedNavButton(label, icon, self._tokens, self)
        btn.setToolTip(label if self._collapsed else "")
        btn.setProperty("collapsed", self._collapsed)
        btn.set_label_opacity(0.0 if self._collapsed else 1.0)
        btn.clicked.connect(lambda _checked=False, k=key: self.select(k, emit=True))
        insert_idx = len(self._order)
        self._layout.insertWidget(insert_idx, btn)
        self._buttons[key] = btn
        self._order.append(key)
        return btn

    def set_item_visible(self, key: str, visible: bool) -> None:
        btn = self._buttons.get(key)
        if btn is not None:
            btn.setVisible(visible)
            QtCore.QTimer.singleShot(0, self._snap_pill)

    def update_item_icon(self, key: str, icon: QtGui.QIcon) -> None:
        btn = self._buttons.get(key)
        if btn is not None:
            btn.setIcon(icon)

    def update_item_label(self, key: str, label: str) -> None:
        if key not in self._buttons:
            return
        self._labels[key] = label
        btn = self._buttons[key]
        btn.setToolTip(label if self._collapsed else "")
        btn.setText(label)

    def select(self, key: str, *, emit: bool = False) -> None:
        if key not in self._buttons:
            return
        self._active_key = key
        for k, btn in self._buttons.items():
            btn.set_active(k == key)
        target_btn = self._buttons[key]
        target_y = float(target_btn.y())
        self._pill_h = float(max(34, target_btn.height()))
        dur = self._motion.duration(200)
        if dur <= 0 or target_y <= 0.0:
            self._anim.stop()
            self._pill_y = target_y
            self.update()
        else:
            self._anim.stop()
            self._anim.setDuration(dur)
            self._anim.setStartValue(self._pill_y if self._pill_y > 0 else target_y)
            self._anim.setEndValue(target_y)
            self._anim.start()
        if emit:
            self.pageSelected.emit(key)

    def _snap_pill(self) -> None:
        try:
            btn = self._buttons.get(self._active_key)
            if btn is not None and btn.isVisible():
                self._pill_y = float(btn.y())
                self._pill_h = float(max(34, btn.height()))
                self.update()
        except RuntimeError:
            pass

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._snap_pill()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        QtCore.QTimer.singleShot(0, self._snap_pill)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        btn = self._buttons.get(self._active_key)
        if btn is None or not btn.isVisible():
            return
        y = self._pill_y if self._pill_y > 0 else float(btn.y())
        h = self._pill_h if self._pill_h > 0 else float(max(34, btn.height()))
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pill_rect = QtCore.QRectF(8.0, y, max(20.0, self.width() - 16.0), h)
        border_col = parse_qcolor(self._tokens.accent_border, QtGui)
        fill_col = parse_qcolor(self._tokens.nav_pill, QtGui)
        accent_col = parse_qcolor(self._tokens.accent, QtGui)
        painter.setPen(QtGui.QPen(border_col, 1.0))
        painter.setBrush(fill_col)
        painter.drawRoundedRect(pill_rect, 10.0, 10.0)
        # Left accent bar
        bar_rect = QtCore.QRectF(8.0, y + 7.0, 3.5, max(12.0, h - 14.0))
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(accent_col)
        painter.drawRoundedRect(bar_rect, 2.0, 2.0)
        painter.end()


class _SlideTransitionOverlay(QtWidgets.QWidget):
    """Pure QPainter pixmap slide overlay eliminating QGraphicsOpacityEffect ghosting."""

    def __init__(
        self,
        old_pix: QtGui.QPixmap,
        new_pix: QtGui.QPixmap,
        *,
        axis: str = "vertical",
        direction: int = 1,
        parent: QtWidgets.QWidget,
    ) -> None:
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._old_pix = old_pix
        self._new_pix = new_pix
        self._axis = axis
        self._dir = 1 if direction >= 0 else -1
        self._progress = 0.0
        self.setGeometry(parent.rect())

    def _get_progress(self) -> float:
        return self._progress

    def _set_progress(self, val: float) -> None:
        self._progress = max(0.0, min(1.0, float(val)))
        self.update()

    progress = QtCore.Property(float, _get_progress, _set_progress)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
        t = self._progress
        if self._axis == "horizontal":
            travel = min(56.0, max(24.0, self.width() * 0.12))
            old_dx = -self._dir * travel * t
            new_dx = self._dir * travel * (1.0 - t)
            p.setOpacity(max(0.0, 1.0 - t * 1.15))
            p.drawPixmap(QtCore.QPointF(old_dx, 0.0), self._old_pix)
            p.setOpacity(min(1.0, t))
            p.drawPixmap(QtCore.QPointF(new_dx, 0.0), self._new_pix)
        else:
            travel = min(22.0, max(10.0, self.height() * 0.04))
            old_dy = -self._dir * travel * t
            new_dy = self._dir * travel * (1.0 - t)
            p.setOpacity(max(0.0, 1.0 - t * 1.2))
            p.drawPixmap(QtCore.QPointF(0.0, old_dy), self._old_pix)
            p.setOpacity(min(1.0, t))
            p.drawPixmap(QtCore.QPointF(0.0, new_dy), self._new_pix)
        p.end()


class AnimatedStackedWidget(QtWidgets.QStackedWidget):
    """``QStackedWidget`` with crisp pure-QPainter slide transition (zero ghost silhouettes)."""

    def __init__(
        self,
        motion: MotionConfig,
        parent: QtWidgets.QWidget | None = None,
        *,
        axis: str = "vertical",
    ) -> None:
        super().__init__(parent)
        self._motion = motion
        self._axis = axis
        self._active_anim: QtCore.QAbstractAnimation | None = None
        self._overlay: _SlideTransitionOverlay | None = None

    def _clear_overlay(self) -> None:
        if self._active_anim is not None:
            self._active_anim.stop()
            self._active_anim = None
        if self._overlay is not None:
            self._overlay.hide()
            self._overlay.deleteLater()
            self._overlay = None

    def setCurrentIndexAnimated(self, index: int) -> None:
        prev_idx = self.currentIndex()
        if index < 0 or index >= self.count() or index == prev_idx:
            return
        self._clear_overlay()
        dur = self._motion.duration(170)
        if dur <= 0 or not self.isVisible() or self.width() < 20 or self.height() < 20:
            super().setCurrentIndex(index)
            return
        prev_w = self.widget(prev_idx)
        next_w = self.widget(index)
        for root_w in (prev_w, next_w):
            if root_w is not None:
                for child_btn in root_w.findChildren(QtWidgets.QPushButton):
                    if isinstance(child_btn.graphicsEffect(), _PressScaleEffect):
                        _clear_effect(child_btn)
        old_pix = prev_w.grab() if prev_w is not None else QtGui.QPixmap()
        super().setCurrentIndex(index)
        if old_pix.isNull() or next_w is None:
            return
        new_pix = next_w.grab()
        if new_pix.isNull():
            return
        overlay = _SlideTransitionOverlay(
            old_pix,
            new_pix,
            axis=self._axis,
            direction=1 if index > prev_idx else -1,
            parent=self,
        )
        overlay.show()
        overlay.raise_()
        anim = QtCore.QPropertyAnimation(overlay, b"progress", overlay)
        anim.setDuration(dur)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        anim.finished.connect(self._clear_overlay)
        self._overlay = overlay
        self._active_anim = anim
        anim.start()


class PulseStatusDot(QtWidgets.QWidget):
    """Animated connection-status pulse indicator (online/connecting/degraded/offline)."""

    def __init__(self, motion: MotionConfig, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(18, 18)
        self._motion = motion
        self._state = "online"
        self._color = QtGui.QColor("#22c55e")
        self._phase = 0.0
        self._anim = QtCore.QPropertyAnimation(self, b"pulsePhase", self)
        self._anim.setDuration(1800)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setLoopCount(-1)
        self._anim.setEasingCurve(QtCore.QEasingCurve.Type.InOutSine)
        self.set_state("online")

    def _get_phase(self) -> float:
        return self._phase

    def _set_phase(self, value: float) -> None:
        self._phase = float(value)
        self.update()

    pulsePhase = QtCore.Property(float, _get_phase, _set_phase)

    def set_state(self, state: str, *, color_hex: str | None = None) -> None:
        self._state = state
        palette = {
            "online": "#22c55e",
            "attached": "#38bdf8",
            "connecting": "#38bdf8",
            "standby": "#f59e0b",
            "idle": "#f59e0b",
            "degraded": "#f59e0b",
            "offline": "#ef4444",
            "error": "#ef4444",
        }
        self._color = parse_qcolor(color_hex or palette.get(state, "#22c55e"), QtGui)
        if self._motion.is_reduced or state in ("offline", "error", "degraded", "standby", "idle"):
            self._anim.stop()
            self._phase = 0.0
        elif self._anim.state() != QtCore.QAbstractAnimation.State.Running:
            self._anim.start()
        self.update()

    def refresh_motion(self) -> None:
        self.set_state(self._state)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        if self._anim.state() == QtCore.QAbstractAnimation.State.Running:
            self._anim.pause()
        super().hideEvent(event)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        self._phase = 0.0
        if not self._motion.is_reduced and self._state in ("online", "attached", "connecting"):
            self._anim.stop()
            self._anim.start()
        self.update()
        QtCore.QTimer.singleShot(0, self, self.update)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        if not self._motion.is_reduced and self._state in ("online", "attached", "connecting"):
            halo = QtGui.QColor(self._color)
            halo.setAlphaF(max(0.0, 0.45 * (1.0 - self._phase)))
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            r = 4.0 + (4.5 * self._phase)
            painter.drawEllipse(QtCore.QPointF(cx, cy), r, r)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(QtCore.QPointF(cx, cy), 4.2, 4.2)
        painter.end()


class AnimatedProgressBar(QtWidgets.QProgressBar):
    """``QProgressBar`` that smoothly interpolates value changes."""

    def __init__(self, motion: MotionConfig, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._motion = motion
        self._anim = QtCore.QPropertyAnimation(self, b"value", self)
        self._anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

    def setValueAnimated(self, target: int) -> None:
        clamped = max(self.minimum(), min(self.maximum(), int(target)))
        dur = self._motion.duration(220)
        if dur <= 0:
            self._anim.stop()
            self.setValue(clamped)
            return
        self._anim.stop()
        self._anim.setDuration(dur)
        self._anim.setStartValue(self.value())
        self._anim.setEndValue(clamped)
        self._anim.start()


class CollapsibleDrawer(QtWidgets.QFrame):
    """Side inspector drawer that animates its width open and closed."""

    def __init__(
        self,
        motion: MotionConfig,
        *,
        expanded_width: int = 310,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._motion = motion
        self._expanded_width = expanded_width
        self._is_open = False
        self.setMaximumWidth(0)
        self.setVisible(False)
        self._anim = QtCore.QPropertyAnimation(self, b"maximumWidth", self)
        self._anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._anim.finished.connect(self._on_finished)

    def _on_finished(self) -> None:
        if not self._is_open:
            self.setVisible(False)

    def set_open(self, open_state: bool) -> None:
        self._is_open = bool(open_state)
        dur = self._motion.duration(200)
        if self._is_open:
            self.setVisible(True)
        if dur <= 0:
            self._anim.stop()
            self.setMaximumWidth(self._expanded_width if self._is_open else 0)
            self.setVisible(self._is_open)
            return
        self._anim.stop()
        self._anim.setDuration(dur)
        self._anim.setStartValue(self.maximumWidth())
        self._anim.setEndValue(self._expanded_width if self._is_open else 0)
        self._anim.start()


class _DraggableToastFrame(QtWidgets.QFrame):
    """Toast notification card supporting horizontal drag/flick to dismiss and hover pause."""

    dismissRequested = QtCore.Signal(object, int)

    def __init__(
        self,
        parent: QtWidgets.QWidget,
        *,
        motion: MotionConfig,
        duration_ms: int,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ToastFrame")
        self._motion = motion
        self._dragging = False
        self._press_global_x = 0.0
        self._press_ms = 0
        self._anchor_pos = QtCore.QPoint(0, 0)
        self._drag_dx = 0
        self._hovered = False
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(max(1800, int(duration_ms)))
        self._timer.timeout.connect(self._on_timeout)
        self._timer.start()

    def set_anchor_pos(self, pos: QtCore.QPoint, *, move_now: bool = True) -> None:
        self._anchor_pos = QtCore.QPoint(pos)
        if move_now and not self._dragging:
            self.move(pos)

    def _on_timeout(self) -> None:
        if self._hovered or self._dragging:
            self._timer.start(1400)
            return
        self.dismissRequested.emit(self, 0)

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if not isinstance(child, QtWidgets.QPushButton):
                self._dragging = True
                self._press_global_x = float(event.globalPosition().x())
                self._press_ms = int(QtCore.QTime.currentTime().msecsSinceStartOfDay())
                self._anchor_pos = self.pos()
                self._drag_dx = 0
                self.setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._dragging:
            dx = round(float(event.globalPosition().x()) - self._press_global_x)
            self._drag_dx = max(-220, min(280, dx))
            self.move(self._anchor_pos.x() + self._drag_dx, self._anchor_pos.y())
            eff = self.graphicsEffect()
            if not isinstance(eff, QtWidgets.QGraphicsOpacityEffect):
                eff = QtWidgets.QGraphicsOpacityEffect(self)
                self.setGraphicsEffect(eff)
            eff.setOpacity(max(0.22, 1.0 - abs(self._drag_dx) / 210.0))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._dragging and event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._dragging = False
            self.unsetCursor()
            dx = self._drag_dx
            elapsed = max(1, int(QtCore.QTime.currentTime().msecsSinceStartOfDay()) - self._press_ms)
            velocity = abs(dx) / float(elapsed)
            if abs(dx) >= 78 or (abs(dx) >= 28 and velocity >= 0.45):
                direction = 1 if dx >= 0 else -1
                self._timer.stop()
                self.dismissRequested.emit(self, direction)
                event.accept()
                return
            # Snap smoothly back to anchor position
            dur = self._motion.duration(160)
            if dur <= 0:
                self.move(self._anchor_pos)
                _clear_effect(self)
            else:
                anim = QtCore.QPropertyAnimation(self, b"pos", self)
                anim.setDuration(dur)
                anim.setStartValue(self.pos())
                anim.setEndValue(self._anchor_pos)
                anim.setEasingCurve(QtCore.QEasingCurve.Type.OutBack)
                anim.finished.connect(lambda: _clear_effect(self))
                anim.start()
                _attach_anim(self, "_slider_toast_snap", anim)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class ToastManager(QtCore.QObject):
    """Non-blocking animated toast stack anchored cleanly to the top-right corner."""

    def __init__(
        self,
        host_window: QtWidgets.QWidget,
        motion: MotionConfig,
        tokens: ThemeTokens,
    ) -> None:
        super().__init__(host_window)
        self._host = host_window
        self._motion = motion
        self._tokens = tokens
        self._toasts: list[QtWidgets.QFrame] = []
        self._toast_parts: dict[
            int, tuple[QtWidgets.QLabel, QtWidgets.QLabel, QtWidgets.QFrame, QtWidgets.QPushButton, str]
        ] = {}

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        accent_map = {
            "ok": tokens.ok,
            "warn": tokens.warn,
            "err": tokens.err,
            "info": tokens.accent,
        }
        for frame in list(self._toasts):
            parts = self._toast_parts.get(id(frame))
            if parts is None:
                continue
            title_lbl, body_lbl, stripe, close_btn, kind = parts
            stripe_col = accent_map.get(kind, tokens.accent)
            with contextlib.suppress(RuntimeError):
                stripe.setStyleSheet(f"background: {stripe_col}; border-radius: 2px; border: none;")
                title_lbl.setStyleSheet(f"font-weight: 700; font-size: 14px; color: {tokens.text};")
                body_lbl.setStyleSheet(f"font-size: 13px; color: {tokens.muted};")
                close_btn.setIcon(get_icon("close", color=tokens.muted))
                frame.style().unpolish(frame)
                frame.style().polish(frame)
                frame.update()

    @staticmethod
    def _split_title_body(message: str, kind: str, explicit_title: str | None) -> tuple[str, str]:
        defaults = {
            "ok": "Done",
            "warn": "Notice",
            "err": "Error",
            "info": "Status",
        }
        if explicit_title:
            return explicit_title, message
        raw = (message or "").strip()
        if ": " in raw:
            prefix, rest = raw.split(": ", 1)
            if 2 <= len(prefix) <= 32 and "\n" not in prefix and not prefix.startswith("http"):
                return prefix.strip(), rest.strip()
        return defaults.get(kind, "Notice"), raw

    def show_toast(
        self,
        message: str,
        *,
        kind: str = "info",
        title: str | None = None,
        duration_ms: int = 3800,
    ) -> None:
        accent_map = {
            "ok": self._tokens.ok,
            "warn": self._tokens.warn,
            "err": self._tokens.err,
            "info": self._tokens.accent,
        }
        stripe_col = accent_map.get(kind, self._tokens.accent)
        resolved_title, resolved_body = self._split_title_body(message, kind, title)
        frame = _DraggableToastFrame(self._host, motion=self._motion, duration_ms=duration_ms)
        frame.dismissRequested.connect(lambda f, direction: self._dismiss(f, slide_dir=int(direction)))

        row = QtWidgets.QHBoxLayout(frame)
        row.setContentsMargins(14, 12, 12, 12)
        row.setSpacing(12)

        stripe = QtWidgets.QFrame(frame)
        stripe.setFixedWidth(4)
        stripe.setStyleSheet(f"background: {stripe_col}; border-radius: 2px; border: none;")
        row.addWidget(stripe)

        text_col = QtWidgets.QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(4)

        title_lbl = QtWidgets.QLabel(resolved_title, frame)
        title_lbl.setStyleSheet(f"font-weight: 700; font-size: 14px; color: {self._tokens.text};")
        title_lbl.setWordWrap(True)
        text_col.addWidget(title_lbl)

        body_lbl = QtWidgets.QLabel(resolved_body, frame)
        body_lbl.setStyleSheet(f"font-size: 13px; color: {self._tokens.muted};")
        body_lbl.setWordWrap(True)
        body_lbl.setMaximumWidth(355)
        text_col.addWidget(body_lbl)
        row.addLayout(text_col, 1)

        close_btn = QtWidgets.QPushButton("", frame)
        close_btn.setObjectName("ToastCloseBtn")
        close_btn.setIcon(get_icon("close", color=self._tokens.muted))
        close_btn.setIconSize(QtCore.QSize(14, 14))
        close_btn.setFixedSize(26, 26)
        close_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        close_btn.setToolTip("Dismiss (or drag notification)")
        close_btn.clicked.connect(lambda _c=False, f=frame: self._dismiss(f))
        row.addWidget(close_btn, 0, QtCore.Qt.AlignmentFlag.AlignTop)

        frame.adjustSize()
        frame.setFixedWidth(min(440, max(340, frame.sizeHint().width() + 18)))
        dedup_key = f"{resolved_title}|{resolved_body}"
        frame.setProperty("_slider_toast_msg", dedup_key)
        # Deduplicate identical active toasts and cap stack to 3 visible items
        for existing in list(self._toasts):
            if str(existing.property("_slider_toast_msg") or "") == dedup_key:
                self._dismiss(existing)
        while len(self._toasts) >= 3:
            self._dismiss(self._toasts[0])
        self._toasts.append(frame)
        self._toast_parts[id(frame)] = (title_lbl, body_lbl, stripe, close_btn, kind)
        self._reposition(animate=True, skip_frame=frame)
        frame.show()
        frame.raise_()

        dur = self._motion.duration(180)
        if dur > 0:
            target_pos = frame.pos()
            start_pos = QtCore.QPoint(target_pos.x() + 18, target_pos.y())
            frame.move(start_pos)
            effect = QtWidgets.QGraphicsOpacityEffect(frame)
            effect.setOpacity(0.0)
            frame.setGraphicsEffect(effect)

            group = QtCore.QParallelAnimationGroup(frame)
            fade = QtCore.QPropertyAnimation(effect, b"opacity", group)
            fade.setDuration(dur)
            fade.setStartValue(0.0)
            fade.setEndValue(1.0)
            fade.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
            slide = QtCore.QPropertyAnimation(frame, b"pos", group)
            slide.setDuration(dur)
            slide.setStartValue(start_pos)
            slide.setEndValue(target_pos)
            slide.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
            group.addAnimation(fade)
            group.addAnimation(slide)
            group.finished.connect(lambda: _clear_effect(frame))
            group.start()
            _attach_anim(frame, "_slider_toast_in", group)

    def _reposition(
        self,
        *,
        animate: bool = False,
        skip_frame: QtWidgets.QFrame | None = None,
    ) -> None:
        margin_right = 18
        y = 88
        host_w = max(360, self._host.width())
        dur = self._motion.duration(180) if animate else 0
        for frame in self._toasts:
            frame.adjustSize()
            x = max(12, host_w - frame.width() - margin_right)
            target = QtCore.QPoint(x, y)
            is_dragging = isinstance(frame, _DraggableToastFrame) and frame._dragging
            if frame is skip_frame or not frame.isVisible() or dur <= 0 or is_dragging:
                if isinstance(frame, _DraggableToastFrame):
                    frame.set_anchor_pos(target, move_now=not is_dragging)
                else:
                    frame.move(target)
            elif frame.pos() != target:
                if isinstance(frame, _DraggableToastFrame):
                    frame.set_anchor_pos(target, move_now=False)
                for attr in ("_slider_toast_in", "_slider_toast_reflow"):
                    prev_a = getattr(frame, attr, None)
                    if prev_a is not None:
                        with contextlib.suppress(RuntimeError):
                            prev_a.stop()
                anim = QtCore.QPropertyAnimation(frame, b"pos", frame)
                anim.setDuration(dur)
                anim.setStartValue(frame.pos())
                anim.setEndValue(target)
                anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
                anim.start()
                _attach_anim(frame, "_slider_toast_reflow", anim)
            y += frame.height() + 8

    def on_host_resized(self) -> None:
        self._reposition(animate=False)

    def _dismiss(self, frame: QtWidgets.QFrame, *, slide_dir: int = 0) -> None:
        if frame not in self._toasts:
            return
        self._toasts.remove(frame)
        self._toast_parts.pop(id(frame), None)
        for attr in ("_slider_toast_in", "_slider_toast_reflow"):
            prev_a = getattr(frame, attr, None)
            if prev_a is not None:
                with contextlib.suppress(RuntimeError):
                    prev_a.stop()
        # Immediately glide remaining lower notifications upward while this toast fades out
        self._reposition(animate=True)
        dur = self._motion.duration(150)
        if dur <= 0:
            frame.hide()
            frame.deleteLater()
            return
        effect = frame.graphicsEffect()
        if not isinstance(effect, QtWidgets.QGraphicsOpacityEffect):
            effect = QtWidgets.QGraphicsOpacityEffect(frame)
            effect.setOpacity(1.0)
            frame.setGraphicsEffect(effect)
        group = QtCore.QParallelAnimationGroup(frame)
        fade = QtCore.QPropertyAnimation(effect, b"opacity", group)
        fade.setDuration(dur)
        fade.setStartValue(effect.opacity())
        fade.setEndValue(0.0)
        fade.setEasingCurve(QtCore.QEasingCurve.Type.InQuad)
        group.addAnimation(fade)
        if slide_dir != 0:
            slide = QtCore.QPropertyAnimation(frame, b"pos", group)
            slide.setDuration(dur)
            slide.setStartValue(frame.pos())
            slide.setEndValue(QtCore.QPoint(frame.x() + slide_dir * 160, frame.y()))
            slide.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
            group.addAnimation(slide)

        def _finish() -> None:
            frame.hide()
            frame.deleteLater()

        group.finished.connect(_finish)
        group.start()
        _attach_anim(frame, "_slider_toast_out", group)


def animate_dialog_entrance(dialog: QtWidgets.QDialog, motion: MotionConfig) -> None:
    """Wayland-safe one-shot subtle vertical entrance slide (never uses stuck QGraphicsOpacityEffect)."""
    if bool(dialog.property("_slider_dlg_entered")):
        return
    dialog.setProperty("_slider_dlg_entered", True)
    dur = motion.duration(130)
    if dur <= 0:
        return
    lay = dialog.layout()
    target: QtWidgets.QWidget | None = None
    if lay is not None and lay.count() == 1:
        item = lay.itemAt(0)
        if item is not None and item.widget() is not None:
            target = item.widget()
    if target is None:
        return
    # Ensure no lingering QGraphicsOpacityEffect can ever dim a modal dialog on Qt 6 Wayland
    if target.graphicsEffect() is not None:
        _clear_effect(target)
    end_pos = target.pos()
    start_pos = QtCore.QPoint(end_pos.x(), end_pos.y() - 6)
    target.move(start_pos)
    anim = QtCore.QPropertyAnimation(target, b"pos", target)
    anim.setDuration(dur)
    anim.setStartValue(start_pos)
    anim.setEndValue(end_pos)
    anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
    anim.start()
    _attach_anim(dialog, "_slider_dlg_anim", anim)


def animate_qr_reveal(widget: QtWidgets.QWidget, motion: MotionConfig) -> None:
    """Subtle opacity reveal when switching QR roles or minting a 1-use token."""
    dur = motion.duration(160)
    if dur <= 0:
        return
    effect = QtWidgets.QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.25)
    widget.setGraphicsEffect(effect)
    anim = QtCore.QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(dur)
    anim.setStartValue(0.25)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
    anim.finished.connect(lambda: _clear_effect(widget))
    anim.start()
    _attach_anim(widget, "_slider_qr_anim", anim)


def pulse_card_feedback(widget: QtWidgets.QWidget, motion: MotionConfig) -> None:
    """Brief opacity pulse confirming a sensitive action (Panic Clear / Purge)."""
    dur = motion.duration(240)
    if dur <= 0:
        return
    effect = QtWidgets.QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.55)
    widget.setGraphicsEffect(effect)
    anim = QtCore.QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(dur)
    anim.setStartValue(0.55)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QtCore.QEasingCurve.Type.OutQuad)
    anim.finished.connect(lambda: _clear_effect(widget))
    anim.start()
    _attach_anim(widget, "_slider_pulse_anim", anim)


def fade_in_staggered(widgets: list[QtWidgets.QWidget], motion: MotionConfig) -> None:
    """Stagger entrance opacity of top-level cards on first view (max 5 cards)."""
    dur = motion.duration(170)
    if dur <= 0:
        return
    for idx, widget in enumerate(widgets[:5]):
        effect = QtWidgets.QGraphicsOpacityEffect(widget)
        effect.setOpacity(0.0)
        widget.setGraphicsEffect(effect)
        group = QtCore.QSequentialAnimationGroup(widget)
        if idx > 0:
            group.addPause(idx * 32)
        anim = QtCore.QPropertyAnimation(effect, b"opacity", group)
        anim.setDuration(dur)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        group.addAnimation(anim)
        group.finished.connect(lambda w=widget: _clear_effect(w))
        group.start()
        _attach_anim(widget, "_slider_stagger_anim", group)


_FOCUSABLE_INPUT_TYPES = (
    QtWidgets.QLineEdit,
    QtWidgets.QAbstractSpinBox,
    QtWidgets.QPlainTextEdit,
    QtWidgets.QTextEdit,
)

_ANIMATED_FOCUS_TYPES = (
    QtWidgets.QLineEdit,
    QtWidgets.QComboBox,
    QtWidgets.QSpinBox,
    QtWidgets.QDoubleSpinBox,
    QtWidgets.QPlainTextEdit,
    QtWidgets.QTextEdit,
)


def _is_internal_child_edit(widget: QtWidgets.QWidget) -> bool:
    return isinstance(widget, QtWidgets.QLineEdit) and isinstance(
        widget.parent(), (QtWidgets.QAbstractSpinBox, QtWidgets.QComboBox)
    )


def _is_inside_focusable_input(widget: QtCore.QObject | None) -> bool:
    cur = widget
    for _ in range(5):
        if cur is None:
            return False
        if isinstance(cur, (*_FOCUSABLE_INPUT_TYPES, QtWidgets.QMenu)):
            return True
        cur = cur.parent()
    return False


def _hover_tint_for_widget(
    widget: QtWidgets.QWidget, tokens: ThemeTokens
) -> tuple[QtGui.QColor, QtGui.QColor, float] | None:
    """Return (fill_tint, border_tint, corner_radius) for smooth painted hover overlay."""
    p = lambda c: parse_qcolor(c, QtGui)  # noqa: E731
    if isinstance(widget, QtWidgets.QPushButton):
        name = widget.objectName() or ""
        if name == "NavItemBtn" and bool(widget.property("active")):
            return None
        if name == "WinCloseBtn":
            fill = p(tokens.err)
            fill.setAlpha(96 if tokens.is_dark else 80)
            return fill, p(tokens.err), 6.0
        if name == "WinCtrlBtn":
            fill = p(tokens.text)
            fill.setAlpha(24 if tokens.is_dark else 30)
            bd = QtGui.QColor(fill)
            bd.setAlpha(0)
            return fill, bd, 6.0
        if name == "DangerBtn":
            fill = p(tokens.err)
            fill.setAlpha(64)
            return fill, p(tokens.err), 9.0
        if name == "WarnBtn":
            fill = p(tokens.warn)
            fill.setAlpha(60)
            return fill, p(tokens.warn), 9.0
        if name == "PrimaryBtn" or (name == "TogglePillBtn" and widget.isChecked()):
            fill = QtGui.QColor("#ffffff" if tokens.is_dark else "#000000")
            fill.setAlpha(34 if tokens.is_dark else 38)
            return fill, p(tokens.accent_hover), 9.0
        if name == "FilterChip":
            fill = p(tokens.accent)
            fill.setAlpha(36 if tokens.is_dark else 42)
            return fill, p(tokens.accent_border), 10.0
        if name in ("GhostBtn", "NavItemBtn", "ToastCloseBtn"):
            fill = p(tokens.text)
            fill.setAlpha(20 if tokens.is_dark else 28)
            bd = QtGui.QColor(fill)
            bd.setAlpha(0)
            return fill, bd, 10.0
        fill = p(tokens.accent)
        fill.setAlpha(32 if tokens.is_dark else 40)
        return fill, p(tokens.accent_border), 9.0
    if isinstance(widget, _ANIMATED_FOCUS_TYPES):
        fill = p(tokens.accent)
        fill.setAlpha(14 if tokens.is_dark else 20)
        return fill, p(tokens.accent_border), 8.0
    return None


class _HoverTintOverlay(QtWidgets.QWidget):
    """Mouse-transparent painted overlay for hover tint, tactile press shade, and smooth focus ring."""

    def __init__(
        self,
        fill: QtGui.QColor,
        border: QtGui.QColor,
        radius: float,
        parent: QtWidgets.QWidget,
        *,
        focus_color: QtGui.QColor,
        is_dark: bool,
        is_button: bool,
    ) -> None:
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._fill = QtGui.QColor(fill)
        self._border = QtGui.QColor(border)
        self._radius = radius
        self._focus_color = QtGui.QColor(focus_color)
        self._is_dark = is_dark
        self._is_button = is_button
        self._progress = 0.0
        self._press_progress = 0.0
        self._focus_progress = 0.0
        self.setGeometry(parent.rect())

    def set_spec(
        self,
        fill: QtGui.QColor,
        border: QtGui.QColor,
        radius: float,
        *,
        focus_color: QtGui.QColor | None = None,
    ) -> None:
        self._fill = QtGui.QColor(fill)
        self._border = QtGui.QColor(border)
        self._radius = radius
        if focus_color is not None:
            self._focus_color = QtGui.QColor(focus_color)

    def _sync_geom(self) -> None:
        parent_w = self.parentWidget()
        if parent_w is not None:
            self.setGeometry(parent_w.rect())

    def set_progress(self, val: float) -> None:
        self._progress = max(0.0, min(1.0, float(val)))
        self._sync_geom()
        self.update()

    def set_press_progress(self, val: float) -> None:
        self._press_progress = max(0.0, min(1.0, float(val)))
        self._sync_geom()
        self.update()

    def set_focus_progress(self, val: float) -> None:
        self._focus_progress = max(0.0, min(1.0, float(val)))
        self._sync_geom()
        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        if self._progress <= 0.005 and self._press_progress <= 0.005 and self._focus_progress <= 0.005:
            return
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        w = float(self.width())
        h = float(self.height())
        rect = QtCore.QRectF(0.5, 0.5, max(1.0, w - 1.0), max(1.0, h - 1.0))

        # 1. Hover tint & border strictly inside the button's rounded contour
        if self._progress > 0.005:
            fill = QtGui.QColor(self._fill)
            fill.setAlpha(round(fill.alpha() * self._progress))
            bd = QtGui.QColor(self._border)
            bd.setAlpha(round(bd.alpha() * self._progress))
            p.setBrush(fill)
            p.setPen(QtGui.QPen(bd, 1.0) if bd.alpha() > 0 else QtCore.Qt.PenStyle.NoPen)
            p.drawRoundedRect(rect, self._radius, self._radius)

        # 2. Tactile press darkening & subtle inner rim strictly inside rounded corners
        #    (never paints outside rounded edges -> zero corner-box artifacts on any background)
        if self._is_button and self._press_progress > 0.005:
            shade = QtGui.QColor(0, 0, 0, round((52 if self._is_dark else 32) * self._press_progress))
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(shade)
            p.drawRoundedRect(rect, self._radius, self._radius)

            inner_rim = QtGui.QColor(
                0, 0, 0, round((70 if self._is_dark else 42) * self._press_progress)
            )
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            p.setPen(QtGui.QPen(inner_rim, 1.25))
            inset_rect = QtCore.QRectF(1.25, 1.25, max(1.0, w - 2.5), max(1.0, h - 2.5))
            p.drawRoundedRect(inset_rect, max(2.0, self._radius - 0.75), max(2.0, self._radius - 0.75))

        # 3. Smooth animated 2px focus ring for text/combo/spin inputs
        if self._focus_progress > 0.005:
            fc = QtGui.QColor(self._focus_color)
            fc.setAlpha(round(255 * self._focus_progress))
            frect = QtCore.QRectF(1.0, 1.0, max(1.0, w - 2.0), max(1.0, h - 2.0))
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            p.setPen(QtGui.QPen(fc, 2.0))
            p.drawRoundedRect(frect, self._radius, self._radius)

        p.end()


class _PressScaleEffect(QtWidgets.QGraphicsEffect):
    """Transient HiDPI center-scaling effect (CSS ``transform: scale(0.95)``) installed only while pressed."""

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._scale = 1.0

    def set_scale(self, scale: float) -> None:
        clamped = max(0.80, min(1.0, float(scale)))
        if abs(clamped - self._scale) > 0.0005:
            self._scale = clamped
            self.update()

    def scale_factor(self) -> float:
        return self._scale

    def draw(self, painter: QtGui.QPainter) -> None:
        if not painter.isActive():
            return
        if self._scale >= 0.999:
            self.drawSource(painter)
            return
        offset = QtCore.QPoint()
        if self.sourceIsPixmap():
            pix = self.sourcePixmap(QtCore.Qt.CoordinateSystem.LogicalCoordinates, offset)
        else:
            pix = self.sourcePixmap(QtCore.Qt.CoordinateSystem.DeviceCoordinates, offset)
        if not painter.isActive():
            return
        if pix.isNull():
            self.drawSource(painter)
            return
        painter.save()
        if not self.sourceIsPixmap():
            painter.setWorldTransform(QtGui.QTransform())
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)
        dpr = max(1.0, float(pix.devicePixelRatio()))
        logical_w = float(pix.width()) / dpr if self.sourceIsPixmap() else float(pix.width())
        logical_h = float(pix.height()) / dpr if self.sourceIsPixmap() else float(pix.height())
        cx = float(offset.x()) + logical_w * 0.5
        cy = float(offset.y()) + logical_h * 0.5
        painter.translate(cx, cy)
        painter.scale(self._scale, self._scale)
        painter.translate(-cx, -cy)
        painter.drawPixmap(offset, pix)
        painter.restore()


class SmoothHoverFilter(QtCore.QObject):
    """Zero-flicker 60fps painted hover, CSS-like scale(0.95) press, focus ring, and click-outside blur."""

    def __init__(
        self,
        motion: MotionConfig,
        tokens: ThemeTokens,
        parent: QtCore.QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._motion = motion
        self._tokens = tokens
        self._anims: dict[int, QtCore.QVariantAnimation] = {}
        self._progress: dict[int, float] = {}
        self._press_anims: dict[int, QtCore.QVariantAnimation] = {}
        self._press_progress: dict[int, float] = {}
        self._press_effects: dict[int, _PressScaleEffect] = {}
        self._press_widgets: dict[int, QtWidgets.QPushButton] = {}
        self._focus_anims: dict[int, QtCore.QVariantAnimation] = {}
        self._focus_progress: dict[int, float] = {}
        self._overlays: dict[int, _HoverTintOverlay] = {}

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        focus_col = parse_qcolor(tokens.accent, QtGui)
        for key, ov in list(self._overlays.items()):
            if key in self._press_anims:
                # Preserve active press-release bounce (e.g. clicking the header theme toggle button)
                with contextlib.suppress(RuntimeError):
                    parent_w = ov.parentWidget()
                    if parent_w is not None:
                        spec = _hover_tint_for_widget(parent_w, tokens)
                        if spec is not None:
                            ov.set_spec(spec[0], spec[1], spec[2], focus_color=focus_col)
                            ov.update()
                continue
            self._cancel(key)

    def cancel_all(self) -> None:
        keys = (
            set(self._overlays)
            | set(self._anims)
            | set(self._press_anims)
            | set(self._focus_anims)
            | set(self._press_effects)
        )
        for key in list(keys):
            self._cancel(key)

    def _clear_press_scale(self, key: int) -> None:
        eff = self._press_effects.pop(key, None)
        btn = self._press_widgets.pop(key, None)
        if btn is not None:
            with contextlib.suppress(RuntimeError):
                if eff is not None and btn.graphicsEffect() is eff:
                    _clear_effect(btn)

    def _apply_press_scale(self, key: int, btn: QtWidgets.QPushButton, progress: float) -> None:
        """Apply smooth uniform center scale (0.86 for compact icon-only buttons, 0.95 for labeled buttons)."""
        p = max(0.0, min(1.0, float(progress)))
        is_compact_icon = not (btn.text() or "").strip() and max(btn.width(), btn.height()) <= 44
        shrink = 0.14 if is_compact_icon else 0.05
        scale = 1.0 - (shrink * p)
        if scale >= 0.999 and key not in self._press_anims:
            self._clear_press_scale(key)
            return
        with contextlib.suppress(RuntimeError):
            eff = self._press_effects.get(key)
            cur_eff = btn.graphicsEffect()
            if eff is None or cur_eff is not eff:
                if cur_eff is not None and not isinstance(cur_eff, _PressScaleEffect):
                    return
                eff = _PressScaleEffect(btn)
                btn.setGraphicsEffect(eff)
                self._press_effects[key] = eff
                self._press_widgets[key] = btn
            eff.set_scale(scale)

    def _cancel(self, key: int) -> None:
        for store in (self._anims, self._press_anims, self._focus_anims):
            anim = store.pop(key, None)
            if anim is not None:
                anim.stop()
                anim.deleteLater()
        self._clear_press_scale(key)
        self._progress.pop(key, None)
        self._press_progress.pop(key, None)
        self._focus_progress.pop(key, None)
        ov = self._overlays.pop(key, None)
        if ov is not None:
            with contextlib.suppress(RuntimeError):
                ov.hide()
                ov.deleteLater()

    def _maybe_cleanup(self, key: int) -> None:
        if (
            key not in self._anims
            and key not in self._press_anims
            and key not in self._focus_anims
            and self._progress.get(key, 0.0) <= 0.005
            and self._press_progress.get(key, 0.0) <= 0.005
            and self._focus_progress.get(key, 0.0) <= 0.005
        ):
            self._clear_press_scale(key)
            self._progress.pop(key, None)
            self._press_progress.pop(key, None)
            self._focus_progress.pop(key, None)
            ov = self._overlays.pop(key, None)
            if ov is not None:
                with contextlib.suppress(RuntimeError):
                    ov.hide()
                    ov.deleteLater()

    def _ensure_overlay(self, widget: QtWidgets.QWidget) -> _HoverTintOverlay | None:
        spec = _hover_tint_for_widget(widget, self._tokens)
        if spec is None:
            return None
        fill, border, radius = spec
        focus_col = parse_qcolor(self._tokens.accent, QtGui)
        is_btn = isinstance(widget, QtWidgets.QPushButton)
        key = id(widget)
        ov = self._overlays.get(key)
        if ov is None:
            ov = _HoverTintOverlay(
                fill,
                border,
                radius,
                widget,
                focus_color=focus_col,
                is_dark=self._tokens.is_dark,
                is_button=is_btn,
            )
            ov.show()
            ov.raise_()
            self._overlays[key] = ov
        else:
            ov.set_spec(fill, border, radius, focus_color=focus_col)
            ov.setGeometry(widget.rect())
            ov.show()
            ov.raise_()
        return ov

    def _start_hover(self, widget: QtWidgets.QWidget, *, entering: bool) -> None:
        key = id(widget)
        if entering and (bool(widget.property("noHoverAnim")) or not widget.isEnabled()):
            return
        dur = self._motion.duration(130 if entering else 170)
        old = self._anims.pop(key, None)
        if old is not None:
            old.stop()
            old.deleteLater()
        if not entering:
            # Always fade/clear any existing hover overlay on Leave even if the widget
            # just became active (e.g. NavItemBtn active=True where hover spec is now None).
            ov = self._overlays.get(key)
            if ov is None:
                self._progress.pop(key, None)
                self._maybe_cleanup(key)
                return
            if dur <= 0:
                self._progress[key] = 0.0
                with contextlib.suppress(RuntimeError):
                    ov.set_progress(0.0)
                self._maybe_cleanup(key)
                return
        else:
            if dur <= 0:
                ov = self._ensure_overlay(widget)
                if ov is not None:
                    self._progress[key] = 1.0
                    ov.set_progress(1.0)
                return
            ov = self._ensure_overlay(widget)
            if ov is None:
                return

        start_v = self._progress.get(key, 0.0 if entering else 1.0)
        end_v = 1.0 if entering else 0.0
        if abs(start_v - end_v) < 0.01:
            self._progress[key] = end_v
            with contextlib.suppress(RuntimeError):
                ov.set_progress(end_v)
            if not entering:
                self._maybe_cleanup(key)
            return

        anim = QtCore.QVariantAnimation(self)
        anim.setDuration(dur)
        anim.setStartValue(float(start_v))
        anim.setEndValue(float(end_v))
        anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        def _step(val: Any, k: int = key) -> None:
            fv = float(val)
            self._progress[k] = fv
            cur = self._overlays.get(k)
            if cur is not None:
                with contextlib.suppress(RuntimeError):
                    cur.set_progress(fv)

        def _done(k: int = key) -> None:
            self._anims.pop(k, None)
            self._maybe_cleanup(k)

        anim.valueChanged.connect(_step)
        anim.finished.connect(_done)
        self._anims[key] = anim
        anim.start()

    def _start_press(self, widget: QtWidgets.QPushButton, *, pressing: bool) -> None:
        if bool(widget.property("noHoverAnim")) or not widget.isEnabled():
            return
        key = id(widget)
        cur_p = self._press_progress.get(key, 0.0)
        if not pressing and cur_p <= 0.005 and key not in self._press_anims:
            return
        old = self._press_anims.pop(key, None)
        if old is not None:
            old.stop()
            old.deleteLater()
        dur = self._motion.duration(140)
        if dur <= 0:
            self._press_progress[key] = 0.0
            self._clear_press_scale(key)
            ov = self._overlays.get(key)
            if ov is not None:
                with contextlib.suppress(RuntimeError):
                    ov.set_press_progress(0.0)
            self._maybe_cleanup(key)
            return
        if pressing:
            ov = self._ensure_overlay(widget)
            if ov is None:
                return
        else:
            ov = self._overlays.get(key)
        start_v = max(0.25, cur_p) if pressing else cur_p
        end_v = 1.0 if pressing else 0.0
        if pressing:
            self._press_progress[key] = start_v
            self._apply_press_scale(key, widget, start_v)
            if ov is not None:
                with contextlib.suppress(RuntimeError):
                    ov.set_press_progress(start_v)
        if abs(start_v - end_v) < 0.01:
            self._press_progress[key] = end_v
            if ov is not None:
                with contextlib.suppress(RuntimeError):
                    ov.set_press_progress(end_v)
            self._apply_press_scale(key, widget, end_v)
            if not pressing:
                self._maybe_cleanup(key)
            return

        anim = QtCore.QVariantAnimation(self)
        anim.setDuration(dur)
        anim.setStartValue(float(start_v))
        anim.setEndValue(float(end_v))
        anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        def _step(val: Any, k: int = key, b: QtWidgets.QPushButton = widget) -> None:
            fv = max(0.0, min(1.0, float(val)))
            self._press_progress[k] = fv
            self._apply_press_scale(k, b, fv)
            cur = self._overlays.get(k)
            if cur is not None:
                with contextlib.suppress(RuntimeError):
                    cur.set_press_progress(fv)

        def _done(k: int = key, b: QtWidgets.QPushButton = widget, is_p: bool = pressing) -> None:
            self._press_anims.pop(k, None)
            if not is_p:
                self._apply_press_scale(k, b, 0.0)
            self._maybe_cleanup(k)

        anim.valueChanged.connect(_step)
        anim.finished.connect(_done)
        self._press_anims[key] = anim
        anim.start()

    def _start_focus(self, widget: QtWidgets.QWidget, *, focused: bool) -> None:
        if bool(widget.property("noHoverAnim")) or not widget.isEnabled():
            return
        key = id(widget)
        old = self._focus_anims.pop(key, None)
        if old is not None:
            old.stop()
            old.deleteLater()
        dur = self._motion.duration(140 if focused else 160)
        if dur <= 0:
            if focused:
                ov = self._ensure_overlay(widget)
                if ov is not None:
                    self._focus_progress[key] = 1.0
                    ov.set_focus_progress(1.0)
            else:
                self._focus_progress[key] = 0.0
                ov = self._overlays.get(key)
                if ov is not None:
                    with contextlib.suppress(RuntimeError):
                        ov.set_focus_progress(0.0)
                self._maybe_cleanup(key)
            return
        ov = self._ensure_overlay(widget)
        if ov is None:
            return
        start_v = self._focus_progress.get(key, 0.0 if focused else 1.0)
        end_v = 1.0 if focused else 0.0
        if abs(start_v - end_v) < 0.01:
            self._focus_progress[key] = end_v
            ov.set_focus_progress(end_v)
            if not focused:
                self._maybe_cleanup(key)
            return

        anim = QtCore.QVariantAnimation(self)
        anim.setDuration(dur)
        anim.setStartValue(float(start_v))
        anim.setEndValue(float(end_v))
        anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        def _step(val: Any, k: int = key) -> None:
            fv = float(val)
            self._focus_progress[k] = fv
            cur = self._overlays.get(k)
            if cur is not None:
                with contextlib.suppress(RuntimeError):
                    cur.set_focus_progress(fv)

        def _done(k: int = key) -> None:
            self._focus_anims.pop(k, None)
            self._maybe_cleanup(k)

        anim.valueChanged.connect(_step)
        anim.finished.connect(_done)
        self._focus_anims[key] = anim
        anim.start()

    def _refresh_button_spec_after_click(self, widget: QtWidgets.QPushButton) -> None:
        with contextlib.suppress(RuntimeError):
            key = id(widget)
            if key not in self._overlays or not widget.isVisible() or not widget.isEnabled():
                return
            if _hover_tint_for_widget(widget, self._tokens) is None:
                # Widget transitioned to active NavItemBtn -> clear hover overlay immediately
                self._start_hover(widget, entering=False)
                return
            self._ensure_overlay(widget)

    def _has_state(self, key: int) -> bool:
        return (
            key in self._overlays
            or key in self._anims
            or key in self._press_anims
            or key in self._focus_anims
            or key in self._press_effects
        )

    def _handle_button_release(self, btn: QtWidgets.QPushButton, event: QtCore.QEvent) -> None:
        self._start_press(btn, pressing=False)
        inside = False
        with contextlib.suppress(RuntimeError):
            me = cast(QtGui.QMouseEvent, event)
            pos = me.position().toPoint()
            inside = btn.rect().contains(pos) or btn.underMouse()
        if inside and _hover_tint_for_widget(btn, self._tokens) is not None:
            self._start_hover(btn, entering=True)
            QtCore.QTimer.singleShot(0, lambda w=btn: self._refresh_button_spec_after_click(w))
        else:
            self._start_hover(btn, entering=False)

    def _sync_overlay_size(self, key: int, watched: QtWidgets.QWidget) -> None:
        ov = self._overlays.get(key)
        if ov is not None:
            with contextlib.suppress(RuntimeError):
                ov.setGeometry(watched.rect())

    _HANDLED_EVENTS = frozenset(
        {
            QtCore.QEvent.Type.Enter,
            QtCore.QEvent.Type.Leave,
            QtCore.QEvent.Type.MouseButtonPress,
            QtCore.QEvent.Type.MouseButtonDblClick,
            QtCore.QEvent.Type.MouseButtonRelease,
            QtCore.QEvent.Type.FocusIn,
            QtCore.QEvent.Type.FocusOut,
            QtCore.QEvent.Type.Resize,
            QtCore.QEvent.Type.Move,
            QtCore.QEvent.Type.Hide,
            QtCore.QEvent.Type.EnabledChange,
            QtCore.QEvent.Type.Destroy,
        }
    )

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        et = event.type()
        if et not in self._HANDLED_EVENTS:
            return False

        # Click-outside blur: clicking any non-input surface clears keyboard focus from active text/spin inputs
        if et == QtCore.QEvent.Type.MouseButtonPress and isinstance(watched, QtWidgets.QWidget):
            fw = QtWidgets.QApplication.focusWidget()
            if (
                fw is not None
                and isinstance(fw, _FOCUSABLE_INPUT_TYPES)
                and not _is_inside_focusable_input(watched)
            ):
                fw.clearFocus()

        if not isinstance(watched, (QtWidgets.QPushButton, *_ANIMATED_FOCUS_TYPES)):
            return False
        if _is_internal_child_edit(watched):
            return False

        key = id(watched)
        btn = watched if isinstance(watched, QtWidgets.QPushButton) else None
        if et == QtCore.QEvent.Type.Enter:
            self._start_hover(watched, entering=True)
        elif et == QtCore.QEvent.Type.Leave:
            self._start_hover(watched, entering=False)
            if btn is not None and self._press_progress.get(key, 0.0) > 0.005:
                self._start_press(btn, pressing=False)
        elif (
            et
            in (
                QtCore.QEvent.Type.MouseButtonPress,
                QtCore.QEvent.Type.MouseButtonDblClick,
            )
            and btn is not None
        ):
            me = cast(QtGui.QMouseEvent, event)
            if me.button() == QtCore.Qt.MouseButton.LeftButton:
                self._start_press(btn, pressing=True)
        elif et == QtCore.QEvent.Type.MouseButtonRelease and btn is not None:
            self._handle_button_release(btn, event)
        elif et == QtCore.QEvent.Type.FocusIn and btn is None:
            self._start_focus(watched, focused=True)
        elif et == QtCore.QEvent.Type.FocusOut and btn is None:
            self._start_focus(watched, focused=False)
        elif et == QtCore.QEvent.Type.Resize:
            self._sync_overlay_size(key, watched)
        elif et in (
            QtCore.QEvent.Type.Hide,
            QtCore.QEvent.Type.EnabledChange,
            QtCore.QEvent.Type.Destroy,
        ) and self._has_state(key):
            self._cancel(key)
        return False


@dataclass(slots=True)
class _InertialBarState:
    area: QtWidgets.QAbstractScrollArea
    vbar: QtWidgets.QScrollBar
    vel_px_s: float = 0.0
    pos_rem: float = 0.0
    touch_rem: float = 0.0
    friction: float = 3.2
    unit_px: float = 1.0
    gesture_active: bool = False
    last_event_s: float = 0.0
    last_tick_s: float = 0.0
    samples: list[tuple[float, float]] = field(default_factory=list)
    overscroll: float = 0.0
    overscroll_vel: float = 0.0
    applied_shift: int = 0


class SmoothScrollFilter(QtCore.QObject):
    """Browser-grade dt-compensated kinetic touchpad & mouse scroller (Wayland/Sway, X11, Win, macOS).

    Wayland compositors (Sway/wlroots + libinput) emit high-resolution ``wl_pointer.axis`` deltas
    followed by ``wl_pointer.axis_stop`` (``Qt.ScrollPhase.ScrollEnd``) and expect the toolkit to
    synthesize post-lift momentum — just like Chromium/Firefox. Qt Widgets' ``QScrollArea`` has no
    built-in Wayland momentum, so this filter tracks gesture velocity in real time and runs smooth
    exponential deceleration plus damped-spring overscroll bounce on every scroll surface.
    """

    _MAX_OVERSCROLL_PX = 48.0
    _VELOCITY_WINDOW_S = 0.125
    _IDLE_FLING_S = 0.045
    _TOUCH_FRICTION = 3.25
    _WHEEL_FRICTION = 8.6
    _MAX_VEL_PX_S = 6800.0
    _STOP_VEL_PX_S = 28.0

    def __init__(
        self,
        motion: MotionConfig,
        *,
        enabled: bool = True,
        parent: QtCore.QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._motion = motion
        self._enabled = bool(enabled)
        self._states: dict[int, _InertialBarState] = {}
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(12)
        self._timer.timeout.connect(self._tick)

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        if not self._enabled or self._motion.is_reduced:
            self._clear_all()

    def refresh_motion(self) -> None:
        if self._motion.is_reduced:
            self._clear_all()

    def _clear_all(self) -> None:
        for st in list(self._states.values()):
            self._apply_overscroll_shift(st, 0.0)
        self._states.clear()
        self._timer.stop()

    @staticmethod
    def _now_s() -> float:
        return time.monotonic()

    @staticmethod
    def _unit_px_for_area(area: QtWidgets.QAbstractScrollArea) -> float:
        """Pixels per single scrollbar unit (1.0 for pixel-scrolled QScrollArea, ~22 for text/lines)."""
        if isinstance(area, (QtWidgets.QPlainTextEdit, QtWidgets.QTextEdit)):
            return 22.0
        if (
            isinstance(area, QtWidgets.QAbstractItemView)
            and area.verticalScrollMode() == QtWidgets.QAbstractItemView.ScrollMode.ScrollPerItem
        ):
            return 28.0
        return 1.0

    @staticmethod
    def _apply_overscroll_shift(st: _InertialBarState, offset_f: float) -> None:
        shift = round(offset_f)
        if shift == st.applied_shift:
            return
        st.applied_shift = shift
        with contextlib.suppress(RuntimeError):
            if isinstance(st.area, QtWidgets.QScrollArea):
                inner = st.area.widget()
                if inner is not None:
                    base_y = -st.vbar.value()
                    inner.move(inner.x(), base_y - shift)

    @staticmethod
    def _find_scroll_area(watched: QtCore.QObject) -> QtWidgets.QAbstractScrollArea | None:
        w = watched if isinstance(watched, QtWidgets.QWidget) else None
        while w is not None:
            # QComboBox ignores wheel events (never steal scroll); only focused SpinBox/Slider consume wheel
            if isinstance(w, (QtWidgets.QAbstractSpinBox, QtWidgets.QSlider)) and w.hasFocus():
                return None
            if isinstance(w, QtWidgets.QAbstractScrollArea):
                vbar = w.verticalScrollBar()
                if vbar is not None and vbar.maximum() > vbar.minimum():
                    return w
            w = w.parentWidget()
        return None

    def _absorb_boundary_overscroll(self, st: _InertialBarState, excess_px: float) -> None:
        if not isinstance(st.area, QtWidgets.QScrollArea):
            return
        resist = 1.0 / (1.0 + abs(st.overscroll) / 26.0)
        st.overscroll = max(
            -self._MAX_OVERSCROLL_PX,
            min(self._MAX_OVERSCROLL_PX, st.overscroll + excess_px * resist * 0.55),
        )
        self._apply_overscroll_shift(st, st.overscroll)

    @classmethod
    def _touchpad_delta_px(cls, px_y: int, ang_y: int) -> float:
        """Convert Qt Wayland/X11/Win touchpad wheel event delta to downward viewport pixels.

        Wayland ``libinput``/``qtwayland`` emits raw surface units (typically 2-8 px/frame, ~2.5x
        smaller than Chromium/Firefox scaled scroll deltas), so apply browser-parity scaling.
        """
        if px_y != 0:
            mag = abs(px_y)
            if sys.platform != "darwin":
                gain = 1.70 if mag <= 6 else (1.50 if mag <= 18 else 1.30)
            else:
                gain = 1.30 if mag <= 8 else 1.15
            return float(-px_y) * gain
        if ang_y != 0:
            # Wayland wl_pointer v8 value120 / Windows precision touchpad high-res angleDelta
            return (-float(ang_y) / 120.0) * 82.0
        return 0.0

    @staticmethod
    def _is_touchpad_event(
        wheel: QtGui.QWheelEvent, phase: QtCore.Qt.ScrollPhase, px_y: int, ang_y: int
    ) -> bool:
        """Classify touchpad gestures cleanly — never misclassifying fast swipes with |ang_y| >= 120."""
        if phase != QtCore.Qt.ScrollPhase.NoScrollPhase:
            return True
        dev_fn = getattr(wheel, "device", None)
        if callable(dev_fn):
            with contextlib.suppress(Exception):
                dev = dev_fn()
                tp_type = getattr(QtGui.QInputDevice.DeviceType, "TouchPad", None)
                if dev is not None and tp_type is not None and dev.type() == tp_type:
                    return True
        if px_y != 0:
            return True
        return ang_y != 0 and (abs(ang_y) % 120) != 0

    @classmethod
    def _compute_fling_vel_px_s(cls, samples: list[tuple[float, float]], now_s: float) -> float:
        """Estimate kinetic launch velocity in px/s over recent gesture samples."""
        recent = [(t, dy) for t, dy in samples if (now_s - t) <= cls._VELOCITY_WINDOW_S]
        if not recent:
            return 0.0
        total_dy = sum(dy for _, dy in recent)
        if abs(total_dy) < 1.5:
            return 0.0
        direction = 1.0 if total_dy > 0 else -1.0
        same_dir = [(t, dy) for t, dy in recent if (dy * direction) > 0]
        if not same_dir:
            return 0.0

        # Trim a single trailing finger-lift brake sample if we have >= 3 samples
        active = same_dir
        if len(same_dir) >= 3:
            peak_step = max(abs(dy) for _, dy in same_dir)
            if abs(same_dir[-1][1]) < peak_step * 0.18:
                active = same_dir[:-1]

        if len(active) == 1:
            # Fast single-frame flick (e.g. quick swipe emitting ScrollBegin -> ScrollEnd)
            dt_single = max(0.014, min(0.040, now_s - active[0][0] + 0.014))
            launch = (active[0][1] / dt_single) * 1.35
        else:
            span_s = max(0.016, active[-1][0] - active[0][0])
            avg_vel = sum(dy for _, dy in active) / span_s
            peak_vel = avg_vel
            for idx, (t0, _) in enumerate(active):
                acc = 0.0
                t_end = t0
                for t1, dy1 in active[idx:]:
                    if (t1 - t0) > 0.036 and acc != 0.0:
                        break
                    acc += dy1
                    t_end = t1
                sub_span = max(0.014, t_end - t0)
                cand = acc / sub_span
                if abs(cand) > abs(peak_vel):
                    peak_vel = cand
            launch = (avg_vel * 0.40 + peak_vel * 0.60) * 1.38

        if abs(launch) < 55.0:
            return 0.0
        return max(-cls._MAX_VEL_PX_S, min(cls._MAX_VEL_PX_S, launch))

    def _launch_touchpad_fling(self, st: _InertialBarState, now_s: float) -> None:
        st.gesture_active = False
        vel = self._compute_fling_vel_px_s(st.samples, now_s)
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("Touchpad fling launch: samples=%d vel_px_s=%.1f", len(st.samples), vel)
        st.samples.clear()
        st.touch_rem = 0.0
        st.last_tick_s = now_s
        if abs(vel) < self._STOP_VEL_PX_S:
            st.vel_px_s = 0.0
            return
        st.friction = self._TOUCH_FRICTION
        st.vel_px_s = vel
        with contextlib.suppress(RuntimeError):
            cur = st.vbar.value()
            lo = st.vbar.minimum()
            hi = st.vbar.maximum()
            if (cur <= lo and vel < 0) or (cur >= hi and vel > 0):
                kick = (vel * 0.016) * 0.8
                self._absorb_boundary_overscroll(st, kick)
                st.overscroll_vel += kick * 12.0
                st.vel_px_s *= 0.35

    def _apply_direct_delta(self, st: _InertialBarState, dy_px: float) -> None:
        units = (dy_px / st.unit_px) + st.touch_rem
        step_i = int(units)
        st.touch_rem = units - step_i
        if step_i == 0:
            return
        vbar = st.vbar
        cur = vbar.value()
        lo = vbar.minimum()
        hi = vbar.maximum()
        raw_nxt = cur + step_i
        nxt = max(lo, min(hi, raw_nxt))
        if nxt != cur:
            if st.overscroll != 0.0:
                st.overscroll = 0.0
                st.overscroll_vel = 0.0
                self._apply_overscroll_shift(st, 0.0)
            vbar.setValue(nxt)
        overflow = raw_nxt - nxt
        if overflow != 0:
            self._absorb_boundary_overscroll(st, float(overflow) * st.unit_px)

    def _tick(self) -> None:
        if self._motion.is_reduced or not self._enabled:
            self._clear_all()
            return
        now_s = self._now_s()
        dead: list[int] = []
        for key, st in list(self._states.items()):
            try:
                vbar = st.vbar
                cur = vbar.value()
                lo = vbar.minimum()
                hi = vbar.maximum()
            except RuntimeError:
                dead.append(key)
                continue

            dt = max(0.004, min(0.05, now_s - st.last_tick_s if st.last_tick_s > 0 else 0.012))
            st.last_tick_s = now_s

            # Fallback kinetic launch if driver omits ScrollEnd after finger lift
            if st.gesture_active:
                if (now_s - st.last_event_s) >= self._IDLE_FLING_S:
                    self._launch_touchpad_fling(st, now_s)
                else:
                    continue

            # 1. Exponential kinetic deceleration (browser-grade smooth coasting)
            if abs(st.vel_px_s) >= self._STOP_VEL_PX_S:
                # Exact integral over dt for exponential decay v(t) = v0 * exp(-k * t)
                decay_factor = math.exp(-st.friction * dt)
                disp_px = st.vel_px_s * ((1.0 - decay_factor) / st.friction)
                st.vel_px_s *= decay_factor

                units = (disp_px / st.unit_px) + st.pos_rem
                step_i = int(units)
                st.pos_rem = units - step_i
                if step_i != 0:
                    raw_nxt = cur + step_i
                    nxt = max(lo, min(hi, raw_nxt))
                    if nxt != cur:
                        vbar.setValue(nxt)
                    overflow = raw_nxt - nxt
                    if overflow != 0:
                        ov_px = float(overflow) * st.unit_px
                        self._absorb_boundary_overscroll(st, ov_px * 0.85)
                        st.overscroll_vel += ov_px * 10.0
                        st.vel_px_s *= 0.35
                if abs(st.vel_px_s) < self._STOP_VEL_PX_S:
                    st.vel_px_s = 0.0
                    st.pos_rem = 0.0

            # 2. Critically-damped spring return for elastic overscroll
            if abs(st.overscroll) > 0.25 or abs(st.overscroll_vel) > 1.5:
                stiffness = 190.0
                damping = 22.0
                accel = -stiffness * st.overscroll - damping * st.overscroll_vel
                st.overscroll_vel += accel * dt
                st.overscroll = max(
                    -self._MAX_OVERSCROLL_PX,
                    min(self._MAX_OVERSCROLL_PX, st.overscroll + st.overscroll_vel * dt),
                )
                self._apply_overscroll_shift(st, st.overscroll)
            elif st.overscroll != 0.0 or st.applied_shift != 0:
                st.overscroll = 0.0
                st.overscroll_vel = 0.0
                self._apply_overscroll_shift(st, 0.0)

            if (
                not st.gesture_active
                and abs(st.vel_px_s) < self._STOP_VEL_PX_S
                and abs(st.overscroll) <= 0.25
                and abs(st.overscroll_vel) <= 1.5
            ):
                self._apply_overscroll_shift(st, 0.0)
                dead.append(key)

        for key in dead:
            self._states.pop(key, None)
        if not self._states:
            self._timer.stop()

    def _handle_scroll_momentum(
        self, st: _InertialBarState, px_y: int, ang_y: int, now_s: float
    ) -> None:
        dy = self._touchpad_delta_px(px_y, ang_y)
        if dy == 0.0:
            return
        st.gesture_active = False
        st.last_event_s = now_s
        if sys.platform == "darwin":
            # macOS AppKit delivers native momentum frames; track directly without double-fling
            st.vel_px_s = 0.0
            self._apply_direct_delta(st, dy)
            return
        est_vel = dy / 0.016
        if abs(st.vel_px_s) < abs(est_vel) or (st.vel_px_s * est_vel) < 0:
            st.vel_px_s = max(-self._MAX_VEL_PX_S, min(self._MAX_VEL_PX_S, est_vel))
        if not self._timer.isActive():
            self._timer.start()

    def _handle_touchpad_wheel(
        self,
        area: QtWidgets.QAbstractScrollArea,
        vbar: QtWidgets.QScrollBar,
        phase: QtCore.Qt.ScrollPhase,
        px_y: int,
        ang_y: int,
        now_s: float,
    ) -> None:
        key = id(vbar)
        st = self._states.get(key)
        if st is None:
            st = _InertialBarState(
                area=area,
                vbar=vbar,
                friction=self._TOUCH_FRICTION,
                unit_px=self._unit_px_for_area(area),
                last_event_s=now_s,
                last_tick_s=now_s,
            )
            self._states[key] = st
        else:
            st.unit_px = self._unit_px_for_area(area)

        if phase == QtCore.Qt.ScrollPhase.ScrollEnd:
            # Sway/wlroots emits TWO wl_pointer.axis_stop events on finger lift (vertical + horizontal).
            # Only launch the fling once while the gesture is active with samples — ignore the duplicate
            # second ScrollEnd so it never zeroes out the kinetic velocity launched 0.1ms earlier!
            if st.gesture_active and st.samples:
                self._launch_touchpad_fling(st, now_s)
                if not self._timer.isActive():
                    self._timer.start()
            elif st.gesture_active:
                st.gesture_active = False
            return

        if phase == QtCore.Qt.ScrollPhase.ScrollMomentum:
            self._handle_scroll_momentum(st, px_y, ang_y, now_s)
            return

        if phase == QtCore.Qt.ScrollPhase.ScrollBegin:
            st.gesture_active = True
            st.vel_px_s = 0.0
            st.pos_rem = 0.0
            st.touch_rem = 0.0
            # Keep recent samples if qtwayland re-emits ScrollBegin mid-gesture within 90ms
            if (now_s - st.last_event_s) > 0.09:
                st.samples.clear()
            st.last_event_s = now_s
            st.last_tick_s = now_s
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug("Touchpad ScrollBegin: px_y=%d ang_y=%d", px_y, ang_y)
            # CRITICAL on Wayland (qtwayland): ScrollBegin carries the first axis delta!
            # Never discard it — fall through to apply and sample immediately.

        dy = self._touchpad_delta_px(px_y, ang_y)
        if dy == 0.0:
            if not self._timer.isActive() and st.gesture_active:
                self._timer.start()
            return

        if (now_s - st.last_event_s) > self._VELOCITY_WINDOW_S:
            st.samples.clear()
        st.last_event_s = now_s
        st.last_tick_s = now_s
        st.gesture_active = True
        st.vel_px_s = 0.0
        st.pos_rem = 0.0
        st.samples.append((now_s, dy))
        cutoff = now_s - self._VELOCITY_WINDOW_S
        if len(st.samples) > 40 or (st.samples and st.samples[0][0] < cutoff):
            st.samples = [(t, d) for t, d in st.samples if t >= cutoff][-40:]

        self._apply_direct_delta(st, dy)
        if not self._timer.isActive():
            self._timer.start()

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        et = event.type()
        if et != QtCore.QEvent.Type.Wheel and et != QtCore.QEvent.Type.MouseButtonPress:
            return False
        if not self._enabled or self._motion.is_reduced:
            return False
        if et == QtCore.QEvent.Type.MouseButtonPress:
            if isinstance(watched, QtWidgets.QScrollBar):
                st = self._states.get(id(watched))
                if st is not None:
                    st.vel_px_s = 0.0
                    st.gesture_active = False
            return False
        if isinstance(watched, QtWidgets.QWidget):
            with contextlib.suppress(Exception):
                from .widgets import AnimatedHintPopup

                AnimatedHintPopup.dismiss_for_window(watched.window(), animate=True)
        wheel = cast(QtGui.QWheelEvent, event)
        if wheel.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            return False
        area = self._find_scroll_area(watched)
        if area is None:
            return False
        vbar = area.verticalScrollBar()
        phase = wheel.phase()
        px_y = int(wheel.pixelDelta().y())
        ang_y = int(wheel.angleDelta().y())
        now_s = self._now_s()

        if self._is_touchpad_event(wheel, phase, px_y, ang_y):
            self._handle_touchpad_wheel(area, vbar, phase, px_y, ang_y, now_s)
            wheel.accept()
            return True

        if ang_y == 0 and px_y == 0:
            return False
        notches = (-float(ang_y) / 120.0) if ang_y != 0 else (-float(px_y) / 48.0)
        impulse_px_s = notches * 1780.0
        key = id(vbar)
        st = self._states.get(key)
        if st is None:
            st = _InertialBarState(
                area=area,
                vbar=vbar,
                vel_px_s=impulse_px_s,
                friction=self._WHEEL_FRICTION,
                unit_px=self._unit_px_for_area(area),
                last_event_s=now_s,
                last_tick_s=now_s,
            )
            self._states[key] = st
        else:
            st.gesture_active = False
            st.friction = self._WHEEL_FRICTION
            st.unit_px = self._unit_px_for_area(area)
            st.last_event_s = now_s
            st.last_tick_s = now_s
            if (st.vel_px_s > 0) != (impulse_px_s > 0):
                st.vel_px_s = impulse_px_s
                st.pos_rem = 0.0
            else:
                st.vel_px_s = max(
                    -self._MAX_VEL_PX_S, min(self._MAX_VEL_PX_S, st.vel_px_s + impulse_px_s * 0.95)
                )
        if not self._timer.isActive():
            self._timer.start()
        wheel.accept()
        return True


class BusySpinnerWidget(QtWidgets.QWidget):
    """Lightweight 60fps circular arc loading indicator for async operations."""

    def __init__(
        self,
        tokens: ThemeTokens,
        *,
        size: int = 18,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._angle = 0
        self.setFixedSize(size, size)
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self.setVisible(False)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def start(self) -> None:
        self.setVisible(True)
        if not self._timer.isActive():
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self.setVisible(False)

    def _tick(self) -> None:
        self._angle = (self._angle + 12) % 360
        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pen = QtGui.QPen(parse_qcolor(self._tokens.accent, QtGui), 2.2)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        r = QtCore.QRectF(2.5, 2.5, self.width() - 5.0, self.height() - 5.0)
        p.drawArc(r, -self._angle * 16, 250 * 16)
        p.end()


class _AutoHideScrollOverlay(QtWidgets.QWidget):
    """Sleek mouse-transparent pill thumb overlay that smoothly fades in on scroll/hover and hides when idle."""

    def __init__(
        self,
        bar: QtWidgets.QScrollBar,
        tokens: ThemeTokens,
        motion: MotionConfig,
    ) -> None:
        super().__init__(bar)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._bar = bar
        self._tokens = tokens
        self._motion = motion
        self._alpha = 0.0
        self._hovered = False
        self._dragging = False
        self._anim: QtCore.QVariantAnimation | None = None
        self._hide_timer = QtCore.QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(950)
        self._hide_timer.timeout.connect(self._on_idle_timeout)
        self.setGeometry(bar.rect())
        self.show()
        self.raise_()

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def reveal(self, *, hovered: bool | None = None, dragging: bool | None = None) -> None:
        if hovered is not None:
            self._hovered = hovered
        if dragging is not None:
            self._dragging = dragging
        if self._bar.maximum() <= self._bar.minimum():
            self._fade_to(0.0, dur_ms=100)
            return
        target = 0.90 if (self._hovered or self._dragging) else 0.62
        self._fade_to(target, dur_ms=110)
        if self._hovered or self._dragging:
            self._hide_timer.stop()
        else:
            self._hide_timer.start()

    def on_leave(self) -> None:
        self._hovered = False
        if not self._dragging:
            self._hide_timer.start(550)

    def _on_idle_timeout(self) -> None:
        if not self._hovered and not self._dragging:
            self._fade_to(0.0, dur_ms=340)

    def _fade_to(self, target: float, *, dur_ms: int) -> None:
        if self._anim is not None:
            self._anim.stop()
            self._anim.deleteLater()
            self._anim = None
        dur = self._motion.duration(dur_ms)
        if dur <= 0 or abs(self._alpha - target) < 0.01:
            self._alpha = target
            self.update()
            return
        anim = QtCore.QVariantAnimation(self)
        anim.setDuration(dur)
        anim.setStartValue(float(self._alpha))
        anim.setEndValue(float(target))
        anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        def _step(val: Any) -> None:
            self._alpha = max(0.0, min(1.0, float(val)))
            self.update()

        anim.valueChanged.connect(_step)
        self._anim = anim
        anim.start()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        if self._alpha <= 0.005 or self._bar.maximum() <= self._bar.minimum():
            return
        opt = QtWidgets.QStyleOptionSlider()
        self._bar.initStyleOption(opt)
        handle = self._bar.style().subControlRect(
            QtWidgets.QStyle.ComplexControl.CC_ScrollBar,
            opt,
            QtWidgets.QStyle.SubControl.SC_ScrollBarSlider,
            self._bar,
        )
        if not handle.isValid():
            return
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        base_col = parse_qcolor(
            self._tokens.muted if (self._hovered or self._dragging) else self._tokens.border_strong,
            QtGui,
        )
        col = QtGui.QColor(base_col)
        col.setAlphaF(min(1.0, self._alpha))
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(col)
        if self._bar.orientation() == QtCore.Qt.Orientation.Vertical:
            pill_w = 6.0 if (self._hovered or self._dragging) else 4.5
            x = self.width() - pill_w - 2.5
            r = QtCore.QRectF(
                x, float(handle.y()) + 2.0, pill_w, max(24.0, float(handle.height()) - 4.0)
            )
            p.drawRoundedRect(r, pill_w / 2.0, pill_w / 2.0)
        else:
            pill_h = 6.0 if (self._hovered or self._dragging) else 4.5
            y = self.height() - pill_h - 2.5
            r = QtCore.QRectF(float(handle.x()) + 2.0, y, max(24.0, float(handle.width()) - 4.0), pill_h)
            p.drawRoundedRect(r, pill_h / 2.0, pill_h / 2.0)
        p.end()


class AutoHideScrollBarFilter(QtCore.QObject):
    """App-wide filter that gives every QScrollBar smooth auto-hide overlay behavior."""

    def __init__(
        self,
        motion: MotionConfig,
        tokens: ThemeTokens,
        parent: QtCore.QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._motion = motion
        self._tokens = tokens
        self._overlays: dict[int, _AutoHideScrollOverlay] = {}

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        for key in list(self._overlays):
            ov = self._overlays.get(key)
            if ov is not None:
                try:
                    ov.set_theme(tokens)
                except RuntimeError:
                    self._overlays.pop(key, None)

    def _ensure(self, bar: QtWidgets.QScrollBar) -> _AutoHideScrollOverlay:
        key = id(bar)
        ov = self._overlays.get(key)
        if ov is not None:
            try:
                ov.setGeometry(bar.rect())
                return ov
            except RuntimeError:
                self._overlays.pop(key, None)
        ov = _AutoHideScrollOverlay(bar, self._tokens, self._motion)
        self._overlays[key] = ov
        bar.valueChanged.connect(lambda _v, k=key: self._on_bar_activity(k))
        bar.rangeChanged.connect(lambda _lo, _hi, k=key: self._on_bar_range(k))
        return ov

    def _on_bar_activity(self, key: int) -> None:
        ov = self._overlays.get(key)
        if ov is not None:
            try:
                ov.reveal()
            except RuntimeError:
                self._overlays.pop(key, None)

    def _on_bar_range(self, key: int) -> None:
        ov = self._overlays.get(key)
        if ov is not None:
            try:
                if ov._bar.maximum() <= ov._bar.minimum():
                    ov._fade_to(0.0, dur_ms=80)
                else:
                    ov.update()
            except RuntimeError:
                self._overlays.pop(key, None)

    _HANDLED_EVENTS = frozenset(
        {
            QtCore.QEvent.Type.Show,
            QtCore.QEvent.Type.Resize,
            QtCore.QEvent.Type.Enter,
            QtCore.QEvent.Type.Leave,
            QtCore.QEvent.Type.MouseButtonPress,
            QtCore.QEvent.Type.MouseButtonRelease,
            QtCore.QEvent.Type.Destroy,
        }
    )

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        et = event.type()
        if et not in self._HANDLED_EVENTS or not isinstance(watched, QtWidgets.QScrollBar):
            return False
        key = id(watched)
        if et == QtCore.QEvent.Type.Show:
            self._ensure(watched)
        elif et == QtCore.QEvent.Type.Resize:
            ov = self._overlays.get(key)
            if ov is not None:
                with contextlib.suppress(RuntimeError):
                    ov.setGeometry(watched.rect())
        elif et == QtCore.QEvent.Type.Enter:
            self._ensure(watched).reveal(hovered=True)
        elif et == QtCore.QEvent.Type.Leave:
            ov = self._overlays.get(key)
            if ov is not None:
                with contextlib.suppress(RuntimeError):
                    ov.on_leave()
        elif et == QtCore.QEvent.Type.MouseButtonPress:
            self._ensure(watched).reveal(dragging=True)
        elif et == QtCore.QEvent.Type.MouseButtonRelease:
            ov = self._overlays.get(key)
            if ov is not None:
                with contextlib.suppress(RuntimeError):
                    ov.reveal(dragging=False)
        elif et == QtCore.QEvent.Type.Destroy:
            self._overlays.pop(key, None)
        return False


def apply_primary_glow(
    button: QtWidgets.QPushButton,
    color_hex: str,
    motion: MotionConfig,
) -> None:
    """Attach a subtle compositor-friendly glow shadow to a primary CTA button."""
    if motion.is_reduced:
        _clear_effect(button)
        return
    shadow = QtWidgets.QGraphicsDropShadowEffect(button)
    shadow.setBlurRadius(16)
    shadow.setOffset(0, 2)
    col = parse_qcolor(color_hex, QtGui)
    col.setAlpha(85)
    shadow.setColor(col)
    button.setGraphicsEffect(shadow)
