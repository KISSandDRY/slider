"""Settings dialog for Appearance, Motion, Language, Dev Mode, Tray behavior, and Opt-In Updates."""

from __future__ import annotations

from collections.abc import Callable

from PySide6 import QtCore, QtWidgets

from .i18n import LANGUAGE_LABELS
from .icons import qt_text
from .theme import GuiPreferences
from .widgets import StyledComboBox, StyledSpinBox, ToggleSwitch


class SettingsDialog(QtWidgets.QDialog):
    """Host desktop GUI preferences dialog (persisted with 0o600 unless --zero-trace)."""

    def __init__(
        self,
        prefs: GuiPreferences,
        *,
        is_ephemeral: bool,
        on_apply: Callable[[GuiPreferences], None],
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Slider Settings")
        self.setModal(True)
        self.resize(470, 420)
        self._prefs = prefs
        self._is_ephemeral = is_ephemeral
        self._on_apply = on_apply
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        title = QtWidgets.QLabel("Slider Settings", self)
        title.setObjectName("PageTitle")
        lay.addWidget(title)

        form = QtWidgets.QFormLayout()
        form.setSpacing(10)

        self.theme_combo = StyledComboBox(self)
        self.theme_combo.addItem("System (Auto)", "system")
        self.theme_combo.addItem("Dark", "dark")
        self.theme_combo.addItem("Light", "light")
        self.theme_combo.addItem("High Contrast", "high_contrast")
        idx = self.theme_combo.findData(self._prefs.theme)
        if idx >= 0:
            self.theme_combo.setCurrentIndex(idx)

        self.lang_combo = StyledComboBox(self)
        for code, lbl in LANGUAGE_LABELS:
            self.lang_combo.addItem(lbl, code)
        lidx = self.lang_combo.findData(self._prefs.language)
        if lidx >= 0:
            self.lang_combo.setCurrentIndex(lidx)

        self.interval_spin = StyledSpinBox(self)
        self.interval_spin.setRange(250, 5000)
        self.interval_spin.setSingleStep(250)
        self.interval_spin.setSuffix(" ms")
        self.interval_spin.setValue(self._prefs.telemetry_interval_ms)

        form.addRow("Appearance Theme:", self.theme_combo)
        form.addRow("Interface Language:", self.lang_combo)
        form.addRow("Telemetry Refresh Rate:", self.interval_spin)
        lay.addLayout(form)

        self.reduce_motion_chk = ToggleSwitch(
            "Reduce animations (instant transitions, static status dot)"
        )
        self.reduce_motion_chk.setChecked(self._prefs.reduce_motion)

        self.smooth_scroll_chk = ToggleSwitch("Smooth inertial scrolling")
        self.smooth_scroll_chk.setChecked(self._prefs.smooth_scrolling)

        self.dev_mode_chk = ToggleSwitch(qt_text("Enable Dev Mode & Host Workbench page"))
        self.dev_mode_chk.setChecked(self._prefs.dev_mode)

        self.close_tray_chk = ToggleSwitch("Minimize to system tray when closing the window")
        self.close_tray_chk.setChecked(self._prefs.close_to_tray)

        self.updates_chk = ToggleSwitch("Opt in to checking GitHub Releases on startup")
        self.updates_chk.setChecked(self._prefs.check_updates_opt_in)

        self.prerelease_chk = ToggleSwitch("Include pre-release versions when checking updates")
        self.prerelease_chk.setChecked(self._prefs.include_prerelease)

        for chk in (
            self.reduce_motion_chk,
            self.smooth_scroll_chk,
            self.dev_mode_chk,
            self.close_tray_chk,
            self.updates_chk,
            self.prerelease_chk,
        ):
            lay.addWidget(chk)

        if self._is_ephemeral:
            note = QtWidgets.QLabel(
                "Zero-Trace (--zero-trace) active: settings apply to this session only and will not be saved to disk."
            )
            note.setObjectName("MutedLabel")
            note.setWordWrap(True)
            lay.addWidget(note)

        lay.addStretch(1)
        btns = QtWidgets.QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QtWidgets.QPushButton("Cancel")
        cancel_btn.setAutoDefault(False)
        cancel_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        cancel_btn.clicked.connect(self.reject)
        save_btn = QtWidgets.QPushButton(qt_text("Save & Apply"))
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self._save)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        lay.addLayout(btns)

    def _save(self) -> None:
        updated = GuiPreferences(
            theme=str(self.theme_combo.currentData() or "dark"),
            ui_font_size=self._prefs.ui_font_size,
            reduce_motion=self.reduce_motion_chk.isChecked(),
            smooth_scrolling=self.smooth_scroll_chk.isChecked(),
            dev_mode=self.dev_mode_chk.isChecked(),
            close_to_tray=self.close_tray_chk.isChecked(),
            tray_hint_shown=self._prefs.tray_hint_shown,
            check_updates_opt_in=self.updates_chk.isChecked(),
            include_prerelease=self.prerelease_chk.isChecked(),
            telemetry_interval_ms=self.interval_spin.value(),
            auto_apply_settings=self._prefs.auto_apply_settings,
            default_search_mode=self._prefs.default_search_mode,
            language=str(self.lang_combo.currentData() or "en"),
        ).normalized()
        self._on_apply(updated)
        self.accept()
