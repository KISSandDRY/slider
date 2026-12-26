"""60fps native Qt 6 animation primitives with global Reduce-Animations support."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import Any, cast

from PySide6 import QtCore, QtGui, QtWidgets

from .icons import get_icon, qt_text
from .theme import ThemeTokens, parse_qcolor


def _attach_anim(owner: Any, key: str, anim: Any) -> None:
    """Keep a strong reference to a Qt animation on its owning widget without mypy/B010 noise."""
    setattr(owner, key, anim)


def _clear_effect(widget: QtWidgets.QWidget) -> None:
    widget.setGraphicsEffect(cast(Any, None))


@dataclass(slots=True)
class MotionConfig:
    """Centralized motion configuration shared across all cockpit widgets."""

    reduce_motion: bool = False

    def duration(self, ms: int) -> int:
        return 0 if self.reduce_motion else max(0, ms)


class AnimatedNavRail(QtWidgets.QFrame):
    """Collapsible sidebar navigation rail with a smooth sliding active-indicator pill."""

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
        self._buttons: dict[str, QtWidgets.QPushButton] = {}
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

    def _get_rail_width(self) -> int:
        return int(self.width())

    def _set_rail_width(self, value: int) -> None:
        self.setFixedWidth(max(self._collapsed_width, int(value)))

    railWidth = QtCore.Property(int, _get_rail_width, _set_rail_width)

    @property
    def is_collapsed(self) -> bool:
        return self._collapsed

    def set_expanded_width(self, width: int) -> None:
        self._expanded_width = max(164, int(width))
        if not self._collapsed:
            self.setFixedWidth(self._expanded_width)

    def set_collapsed(self, collapsed: bool) -> None:
        want = bool(collapsed)
        if want == self._collapsed:
            return
        self._collapsed = want
        for k, btn in self._buttons.items():
            btn.setText("" if want else qt_text(self._labels[k]))
            btn.setProperty("collapsed", want)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        target_w = self._collapsed_width if want else self._expanded_width
        dur = self._motion.duration(180)
        if dur <= 0:
            self._width_anim.stop()
            self.setFixedWidth(target_w)
        else:
            self._width_anim.stop()
            self._width_anim.setDuration(dur)
            self._width_anim.setStartValue(self.width())
            self._width_anim.setEndValue(target_w)
            self._width_anim.start()
        QtCore.QTimer.singleShot(0, self._snap_pill)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def add_item(self, key: str, label: str, icon: QtGui.QIcon) -> QtWidgets.QPushButton:
        self._labels[key] = label
        btn = QtWidgets.QPushButton("" if self._collapsed else qt_text(label), self)
        btn.setObjectName("NavItemBtn")
        btn.setIcon(icon)
        btn.setIconSize(QtCore.QSize(22, 22))
        btn.setMinimumHeight(40)
        btn.setToolTip(label)
        btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        btn.setProperty("active", False)
        btn.setProperty("collapsed", self._collapsed)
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

    def select(self, key: str, *, emit: bool = False) -> None:
        if key not in self._buttons:
            return
        self._active_key = key
        for k, btn in self._buttons.items():
            is_act = k == key
            btn.setProperty("active", is_act)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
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
        btn = self._buttons.get(self._active_key)
        if btn is not None and btn.isVisible():
            self._pill_y = float(btn.y())
            self._pill_h = float(max(34, btn.height()))
            self.update()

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


class AnimatedStackedWidget(QtWidgets.QStackedWidget):
    """``QStackedWidget`` with compositor-friendly opacity crossfade on page change."""

    def __init__(self, motion: MotionConfig, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._motion = motion
        self._active_anim: QtCore.QAbstractAnimation | None = None

    def setCurrentIndexAnimated(self, index: int) -> None:
        if index < 0 or index >= self.count() or index == self.currentIndex():
            return
        if self._active_anim is not None:
            self._active_anim.stop()
            self._active_anim = None
        super().setCurrentIndex(index)
        dur = self._motion.duration(175)
        if dur <= 0:
            return
        target = self.widget(index)
        if target is None:
            return
        effect = QtWidgets.QGraphicsOpacityEffect(target)
        effect.setOpacity(0.18)
        target.setGraphicsEffect(effect)
        anim = QtCore.QPropertyAnimation(effect, b"opacity", target)
        anim.setDuration(dur)
        anim.setStartValue(0.18)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QtCore.QEasingCurve.Type.OutQuart)

        def _cleanup() -> None:
            _clear_effect(target)
            if self._active_anim is anim:
                self._active_anim = None

        anim.finished.connect(_cleanup)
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
        if self._motion.reduce_motion or state in ("offline", "error", "degraded", "standby", "idle"):
            self._anim.stop()
            self._phase = 0.0
        elif self._anim.state() != QtCore.QAbstractAnimation.State.Running:
            self._anim.start()
        self.update()

    def refresh_motion(self) -> None:
        self.set_state(self._state)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        if not self._motion.reduce_motion and self._state in ("online", "attached", "connecting"):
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

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens

    def show_toast(self, message: str, *, kind: str = "info", duration_ms: int = 3200) -> None:
        accent_map = {
            "ok": self._tokens.ok,
            "warn": self._tokens.warn,
            "err": self._tokens.err,
            "info": self._tokens.accent,
        }
        stripe_col = accent_map.get(kind, self._tokens.accent)
        frame = QtWidgets.QFrame(self._host)
        frame.setObjectName("ToastFrame")

        row = QtWidgets.QHBoxLayout(frame)
        row.setContentsMargins(10, 8, 8, 8)
        row.setSpacing(10)

        stripe = QtWidgets.QFrame(frame)
        stripe.setFixedWidth(4)
        stripe.setStyleSheet(f"background: {stripe_col}; border-radius: 2px; border: none;")
        row.addWidget(stripe)

        lbl = QtWidgets.QLabel(message, frame)
        lbl.setWordWrap(True)
        lbl.setMaximumWidth(290)
        row.addWidget(lbl, 1)

        close_btn = QtWidgets.QPushButton("", frame)
        close_btn.setObjectName("ToastCloseBtn")
        close_btn.setIcon(get_icon("close", color=self._tokens.muted))
        close_btn.setIconSize(QtCore.QSize(13, 13))
        close_btn.setFixedSize(24, 24)
        close_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        close_btn.setToolTip("Dismiss")
        close_btn.clicked.connect(lambda _c=False, f=frame: self._dismiss(f))
        row.addWidget(close_btn, 0, QtCore.Qt.AlignmentFlag.AlignTop)

        frame.adjustSize()
        frame.setFixedWidth(min(360, max(240, frame.sizeHint().width() + 12)))
        self._toasts.append(frame)
        self._reposition()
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

        QtCore.QTimer.singleShot(max(1400, duration_ms), lambda f=frame: self._dismiss(f))

    def _reposition(self) -> None:
        margin_right = 18
        y = 88
        host_w = max(360, self._host.width())
        for frame in self._toasts:
            frame.adjustSize()
            x = max(12, host_w - frame.width() - margin_right)
            frame.move(x, y)
            y += frame.height() + 8

    def on_host_resized(self) -> None:
        self._reposition()

    def _dismiss(self, frame: QtWidgets.QFrame) -> None:
        if frame not in self._toasts:
            return
        self._toasts.remove(frame)
        dur = self._motion.duration(140)
        if dur <= 0:
            frame.hide()
            frame.deleteLater()
            self._reposition()
            return
        effect = QtWidgets.QGraphicsOpacityEffect(frame)
        effect.setOpacity(1.0)
        frame.setGraphicsEffect(effect)
        anim = QtCore.QPropertyAnimation(effect, b"opacity", frame)
        anim.setDuration(dur)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.setEasingCurve(QtCore.QEasingCurve.Type.InQuad)

        def _finish() -> None:
            frame.hide()
            frame.deleteLater()
            self._reposition()

        anim.finished.connect(_finish)
        anim.start()
        _attach_anim(frame, "_slider_toast_out", anim)


def animate_dialog_entrance(dialog: QtWidgets.QDialog, motion: MotionConfig) -> None:
    """Wayland-safe entrance fade animating inner child widgets instead of top-level windowOpacity."""
    dur = motion.duration(150)
    if dur <= 0:
        return
    # Never call QDialog.setWindowOpacity() because Wayland QPA rejects it with log noise.
    target: QtWidgets.QWidget | None = None
    lay = dialog.layout()
    if lay is not None and lay.count() == 1:
        item = lay.itemAt(0)
        if item is not None and item.widget() is not None:
            target = item.widget()
    if target is None:
        return
    effect = QtWidgets.QGraphicsOpacityEffect(target)
    effect.setOpacity(0.15)
    target.setGraphicsEffect(effect)
    anim = QtCore.QPropertyAnimation(effect, b"opacity", target)
    anim.setDuration(dur)
    anim.setStartValue(0.15)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
    anim.finished.connect(lambda: _clear_effect(target))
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


def _lerp_color(a: QtGui.QColor, b: QtGui.QColor, t: float) -> str:
    clamped = max(0.0, min(1.0, float(t)))
    r = round(a.red() + (b.red() - a.red()) * clamped)
    g = round(a.green() + (b.green() - a.green()) * clamped)
    bl = round(a.blue() + (b.blue() - a.blue()) * clamped)
    al = round(a.alpha() + (b.alpha() - a.alpha()) * clamped)
    return f"rgba({r}, {g}, {bl}, {al})"


def _hover_palette_for_button(
    btn: QtWidgets.QPushButton, tokens: ThemeTokens
) -> tuple[QtGui.QColor, QtGui.QColor, QtGui.QColor, QtGui.QColor, QtGui.QColor, QtGui.QColor] | None:
    """Return (bg0, bg1, bd0, bd1, fg0, fg1) rest->hover colors for *btn*."""
    name = btn.objectName() or ""
    p = lambda c: parse_qcolor(c, QtGui)  # noqa: E731
    trans = QtGui.QColor(0, 0, 0, 0)
    if name == "DangerBtn":
        return (
            p(tokens.err_bg),
            p(tokens.err),
            p(tokens.err_border),
            p(tokens.err),
            p(tokens.err_text),
            QtGui.QColor("#ffffff"),
        )
    if name == "WarnBtn":
        return (
            p(tokens.warn_bg),
            p(tokens.warn),
            p(tokens.warn_border),
            p(tokens.warn),
            p(tokens.warn_text),
            QtGui.QColor("#000000"),
        )
    if name == "PrimaryBtn":
        return (
            p(tokens.accent),
            p(tokens.accent_hover),
            p(tokens.accent_hover),
            p(tokens.accent_hover),
            p(tokens.text_on_accent),
            p(tokens.text_on_accent),
        )
    if name == "TogglePillBtn":
        if btn.isChecked():
            return (
                p(tokens.accent),
                p(tokens.accent_hover),
                p(tokens.accent_hover),
                p(tokens.accent_hover),
                p(tokens.text_on_accent),
                p(tokens.text_on_accent),
            )
        return (
            p(tokens.surface_2),
            p(tokens.accent_soft),
            p(tokens.border),
            p(tokens.accent_border),
            p(tokens.muted),
            p(tokens.text),
        )
    if name == "FilterChip":
        if btn.isChecked():
            return (
                p(tokens.accent_soft),
                p(tokens.nav_pill),
                p(tokens.accent_border),
                p(tokens.accent),
                p(tokens.accent_text),
                p(tokens.text),
            )
        return (
            p(tokens.surface_well),
            p(tokens.surface_2),
            p(tokens.border),
            p(tokens.accent_border),
            p(tokens.muted),
            p(tokens.text),
        )
    if name == "GhostBtn":
        return (trans, p(tokens.surface_2), trans, p(tokens.border), p(tokens.text), p(tokens.text))
    if name == "NavItemBtn":
        if bool(btn.property("active")):
            return None
        return (trans, p(tokens.surface_2), trans, trans, p(tokens.muted), p(tokens.text))
    if name == "ChipBtn":
        return (
            p(tokens.surface_2),
            p(tokens.accent_soft),
            p(tokens.border),
            p(tokens.accent_border),
            p(tokens.text),
            p(tokens.accent_text),
        )
    if name == "ToastCloseBtn":
        return (trans, p(tokens.surface_2), trans, trans, p(tokens.muted), p(tokens.text))
    return (
        p(tokens.surface_2),
        p(tokens.accent_soft),
        p(tokens.border),
        p(tokens.accent_border),
        p(tokens.text),
        p(tokens.text),
    )


class SmoothHoverFilter(QtCore.QObject):
    """Application-wide 60fps hover color easing for QPushButtons (fixes abrupt QSS hover snaps)."""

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
        self._buttons: dict[int, QtWidgets.QPushButton] = {}

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        for key in list(self._anims):
            self._cancel(key)

    def _cancel(self, key: int) -> None:
        anim = self._anims.pop(key, None)
        if anim is not None:
            anim.stop()
            anim.deleteLater()
        self._progress.pop(key, None)
        btn = self._buttons.pop(key, None)
        if btn is not None:
            with contextlib.suppress(RuntimeError):
                btn.setStyleSheet("")

    def _apply_step(self, key: int, btn: QtWidgets.QPushButton, val: float) -> None:
        self._progress[key] = val
        try:
            if val <= 0.002 or not btn.isEnabled():
                btn.setStyleSheet("")
                return
            pal = _hover_palette_for_button(btn, self._tokens)
            if pal is None:
                btn.setStyleSheet("")
                return
            bg0, bg1, bd0, bd1, fg0, fg1 = pal
            bg = _lerp_color(bg0, bg1, val)
            bd = _lerp_color(bd0, bd1, val)
            fg = _lerp_color(fg0, fg1, val)
            bw = self._tokens.border_width
            name = btn.objectName() or ""
            border_rule = (
                "border: none;"
                if name in ("NavItemBtn", "ToastCloseBtn")
                else f"border: {bw}px solid {bd};"
            )
            radius_rule = " border-radius: 10px;" if name == "FilterChip" else ""
            btn.setStyleSheet(
                f"QPushButton {{ background: {bg}; {border_rule}{radius_rule} color: {fg}; }}"
            )
        except RuntimeError:
            self._cancel(key)

    def _start_hover(self, btn: QtWidgets.QPushButton, *, entering: bool) -> None:
        if bool(btn.property("noHoverAnim")) or not btn.isEnabled():
            return
        dur = self._motion.duration(150 if entering else 185)
        if dur <= 0:
            return
        pal = _hover_palette_for_button(btn, self._tokens)
        if pal is None:
            return
        key = id(btn)
        old = self._anims.pop(key, None)
        if old is not None:
            old.stop()
            old.deleteLater()
        start_v = self._progress.get(key, 0.0 if entering else 1.0)
        end_v = 1.0 if entering else 0.0
        if abs(start_v - end_v) < 0.01:
            if not entering:
                self._cancel(key)
            return
        self._buttons[key] = btn
        anim = QtCore.QVariantAnimation(self)
        anim.setDuration(dur)
        anim.setStartValue(float(start_v))
        anim.setEndValue(float(end_v))
        anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(lambda v, k=key, b=btn: self._apply_step(k, b, float(v)))

        def _done(k: int = key, is_enter: bool = entering) -> None:
            if not is_enter:
                self._cancel(k)
            else:
                self._anims.pop(k, None)

        anim.finished.connect(_done)
        self._anims[key] = anim
        anim.start()

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if isinstance(watched, QtWidgets.QPushButton):
            et = event.type()
            if et == QtCore.QEvent.Type.Enter:
                self._start_hover(watched, entering=True)
            elif et == QtCore.QEvent.Type.Leave:
                self._start_hover(watched, entering=False)
            elif et in (
                QtCore.QEvent.Type.Hide,
                QtCore.QEvent.Type.EnabledChange,
                QtCore.QEvent.Type.MouseButtonRelease,
                QtCore.QEvent.Type.Destroy,
            ):
                key = id(watched)
                if key in self._buttons or key in self._anims:
                    self._cancel(key)
        return False


def apply_primary_glow(
    button: QtWidgets.QPushButton,
    color_hex: str,
    motion: MotionConfig,
) -> None:
    """Attach a subtle compositor-friendly glow shadow to a primary CTA button."""
    if motion.reduce_motion:
        _clear_effect(button)
        return
    shadow = QtWidgets.QGraphicsDropShadowEffect(button)
    shadow.setBlurRadius(16)
    shadow.setOffset(0, 2)
    col = parse_qcolor(color_hex, QtGui)
    col.setAlpha(85)
    shadow.setColor(col)
    button.setGraphicsEffect(shadow)
