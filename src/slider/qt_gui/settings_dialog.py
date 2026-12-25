"""Settings dialog for Appearance, Motion, Dev Mode, Tray behavior, and Opt-In Updates."""

from __future__ import annotations

from collections.abc import Callable

from PySide6 import QtCore, QtWidgets

from .icons import qt_text
from .theme import GuiPreferences


class SettingsDialog(QtWidgets.QDialog):
    """Host desktop GUI preferences dialog (persisted with 0o600 unless --ephemeral)."""

    def __init__(
        self,
        prefs: GuiPreferences,
        *,
        is_ephemeral: bool,
        on_apply: Callable[[GuiPreferences], None],
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Slider Desktop Settings")
        self.setModal(True)
        self.resize(460, 360)
        self._prefs = prefs
        self._is_ephemeral = is_ephemeral
        self._on_apply = on_apply
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        title = QtWidgets.QLabel("Desktop Cockpit Settings", self)
        title.setObjectName("PageTitle")
        lay.addWidget(title)

        form = QtWidgets.QFormLayout()
        form.setSpacing(10)

        self.theme_combo = QtWidgets.QComboBox(self)
        self.theme_combo.addItem("Dark Slate (Default)", "dark")
        self.theme_combo.addItem("Light", "light")
        self.theme_combo.addItem("High Contrast", "high_contrast")
        idx = self.theme_combo.findData(self._prefs.theme)
        if idx >= 0:
            self.theme_combo.setCurrentIndex(idx)

        self.interval_spin = QtWidgets.QSpinBox(self)
        self.interval_spin.setRange(250, 5000)
        self.interval_spin.setSingleStep(250)
        self.interval_spin.setSuffix(" ms")
        self.interval_spin.setValue(self._prefs.telemetry_interval_ms)

        form.addRow("Appearance Theme:", self.theme_combo)
        form.addRow("Telemetry Refresh Rate:", self.interval_spin)
        lay.addLayout(form)

        self.reduce_motion_chk = QtWidgets.QCheckBox(
            "Reduce animations (instant transitions, static status dot)"
        )
        self.reduce_motion_chk.setChecked(self._prefs.reduce_motion)

        self.dev_mode_chk = QtWidgets.QCheckBox(qt_text("Enable Dev Mode & Host Workbench page"))
        self.dev_mode_chk.setChecked(self._prefs.dev_mode)

        self.close_tray_chk = QtWidgets.QCheckBox("Minimize to system tray when closing the window")
        self.close_tray_chk.setChecked(self._prefs.close_to_tray)

        self.updates_chk = QtWidgets.QCheckBox("Opt in to checking GitHub Releases on startup")
        self.updates_chk.setChecked(self._prefs.check_updates_opt_in)

        self.prerelease_chk = QtWidgets.QCheckBox("Include pre-release versions when checking updates")
        self.prerelease_chk.setChecked(self._prefs.include_prerelease)

        for chk in (
            self.reduce_motion_chk,
            self.dev_mode_chk,
            self.close_tray_chk,
            self.updates_chk,
            self.prerelease_chk,
        ):
            lay.addWidget(chk)

        if self._is_ephemeral:
            note = QtWidgets.QLabel(
                "Zero-Trace (--ephemeral) active: settings apply to this session only and will not be saved to disk."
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
            reduce_motion=self.reduce_motion_chk.isChecked(),
            dev_mode=self.dev_mode_chk.isChecked(),
            close_to_tray=self.close_tray_chk.isChecked(),
            check_updates_opt_in=self.updates_chk.isChecked(),
            include_prerelease=self.prerelease_chk.isChecked(),
            telemetry_interval_ms=self.interval_spin.value(),
        ).normalized()
        self._on_apply(updated)
        self.accept()
