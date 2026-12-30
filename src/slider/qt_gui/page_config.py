"""Single-page scrollable Settings workspace with outline jump navigation & automatic live save."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from ..backends.factory import AVAILABLE_BACKENDS
from ..config import DEFAULT_HOST, DEFAULT_PORT, ConfigError
from ..config_lint import lint_config_file
from ..join_security import generate_join_pin
from .animations import MotionConfig
from .bridge import CockpitBackend, InProcessBackend, build_config_from_gui_options
from .i18n import LANGUAGE_LABELS
from .icons import get_icon, qt_text
from .page_session import MODE_ICONS
from .theme import DEFAULT_UI_FONT_SIZE, GuiPreferences, ThemeTokens
from .widgets import (
    AnimatedRevealContainer,
    CardFrame,
    FlowContainer,
    HelpHintButton,
    PillBadge,
    SegmentedControl,
    StyledComboBox,
    StyledDoubleSpinBox,
    StyledSpinBox,
    ToggleSwitch,
    attach_search_icon,
    cap_field,
    update_search_icon_theme,
)

LABEL_COL_WIDTH = 165

THEME_OPTIONS: tuple[tuple[str, str], ...] = (
    ("system", "System"),
    ("dark", "Dark"),
    ("light", "Light"),
    ("high_contrast", "High Contrast"),
)

UI_PROFILE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("simple", "Simple"),
    ("advanced", "Advanced"),
)

SEARCH_MODE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("regular", "Regular"),
    ("fuzzy", "Fuzzy"),
)

MODE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("presentation", "Presentation"),
    ("remote", "Remote"),
    ("media", "Media"),
    ("navigation", "Nav"),
    ("simple", "Simple"),
)

JUMP_OPTIONS: tuple[tuple[str, str], ...] = (
    ("digits_enter", "Digits + Enter"),
    ("relative_steps", "Relative Steps"),
)

ADMIN_AUTH_OPTIONS: tuple[tuple[str, str], ...] = (
    ("first", "First Join"),
    ("password", "Password"),
)

ROOM_ACCESS_OPTIONS: tuple[tuple[str, str], ...] = (
    ("single", "Single-Client"),
    ("multi", "Multi-Client"),
)

AUTO_TITLE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("off", "Off"),
    ("deck", "Deck Title"),
    ("slide", "Slide Title"),
    ("auto", "Auto (Deck / Slide)"),
    ("custom", "Custom"),
)

POLICY_OPTIONS: tuple[tuple[str, str], ...] = (
    ("allow", "Allow"),
    ("viewer", "Viewer"),
    ("muted", "Muted"),
    ("reject", "Reject"),
)

LOG_LEVEL_OPTIONS: tuple[tuple[str, str], ...] = (
    ("debug", "Debug"),
    ("info", "Info"),
    ("warning", "Warning"),
    ("error", "Error"),
)

OUTLINE_SECTIONS: tuple[tuple[str, str], ...] = (
    ("appearance", "Appearance"),
    ("command_palette", "Command Palette"),
    ("search", "Search"),
    ("session", "Session Mode"),
    ("rehearsal", "Rehearsal"),
    ("deck", "Deck"),
    ("display", "Display"),
    ("input", "Input Backend"),
    ("security", "Security"),
    ("access", "Room Access"),
    ("network", "Network"),
    ("encryption", "TLS Encryption"),
    ("privacy", "Privacy"),
    ("diagnostics", "Diagnostics"),
    ("config_file", "Config File"),
)


class _FilePickerField(QtWidgets.QWidget):
    """Button-first file picker (no raw path text box) with filename badge & Clear button."""

    pathChanged = QtCore.Signal(str)

    def __init__(
        self,
        button_label: str,
        tokens: ThemeTokens,
        *,
        on_browse: Callable[[], None],
        empty_text: str = "None selected",
        icon_name: str = "folder",
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._empty_text = empty_text
        self._icon_name = icon_name

        # Hidden QLineEdit backing store preserves backward-compatible .text()/.setText() hooks
        self.backing_edit = QtWidgets.QLineEdit(self)
        self.backing_edit.setVisible(False)
        self.backing_edit.textChanged.connect(self._sync_from_text)

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self.browse_btn = QtWidgets.QPushButton(button_label, self)
        self.browse_btn.setObjectName("ChipBtn")
        self.browse_btn.setIcon(get_icon(icon_name, color=tokens.text))
        self.browse_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.browse_btn.clicked.connect(on_browse)

        self.badge = PillBadge(empty_text, tokens, tone="neutral", parent=self)
        self.badge.setMaximumWidth(280)

        self.clear_btn = QtWidgets.QPushButton("", self)
        self.clear_btn.setObjectName("GhostBtn")
        self.clear_btn.setFixedSize(26, 26)
        self.clear_btn.setIcon(get_icon("close", color=tokens.muted))
        self.clear_btn.setToolTip("Clear selected path")
        self.clear_btn.setVisible(False)
        self.clear_btn.clicked.connect(self.clear)

        lay.addWidget(self.browse_btn)
        lay.addWidget(self.badge)
        lay.addWidget(self.clear_btn)
        lay.addStretch(1)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.browse_btn.setIcon(get_icon(self._icon_name, color=tokens.text))
        self.clear_btn.setIcon(get_icon("close", color=tokens.muted))
        self._sync_from_text(self.backing_edit.text())

    def set_path(self, path: str, *, emit: bool = True) -> None:
        clean = (path or "").strip()
        if clean == self.backing_edit.text().strip():
            self._sync_from_text(clean)
            return
        self.backing_edit.blockSignals(not emit)
        self.backing_edit.setText(clean)
        self.backing_edit.blockSignals(False)
        self._sync_from_text(clean)
        if emit:
            self.pathChanged.emit(clean)

    def clear(self) -> None:
        self.set_path("", emit=True)

    def _sync_from_text(self, raw: str) -> None:
        clean = (raw or "").strip()
        if clean:
            name = Path(clean).name or clean
            if len(name) > 34:
                name = "…" + name[-31:]
            self.badge.setText(name)
            self.badge.setToolTip(clean)
            self.badge.apply_tone("info", self._tokens)
            self.clear_btn.setVisible(True)
        else:
            self.badge.setText(self._empty_text)
            self.badge.setToolTip("")
            self.badge.apply_tone("neutral", self._tokens)
            self.clear_btn.setVisible(False)


class _AnimatedSettingRow(AnimatedRevealContainer):
    """Collapsible setting row with strictly-clipped height + opacity reveal (never interrupted by refreshes)."""

    def __init__(
        self,
        motion: MotionConfig,
        *,
        label: str = "",
        field: QtWidgets.QWidget | None = None,
        hint: str = "",
        label_width: int = LABEL_COL_WIDTH,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        inner = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(inner)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.setSpacing(12)
        if label:
            lbl = QtWidgets.QLabel(label, inner)
            lbl.setFixedWidth(label_width)
            lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
            lay.addWidget(lbl)
        if field is not None:
            lay.addWidget(field, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)
        if hint:
            lay.addWidget(HelpHintButton(hint, inner), 0, QtCore.Qt.AlignmentFlag.AlignVCenter)
        lay.addStretch(1)
        super().__init__(inner, motion, initially_visible=True, parent=parent)
        self._lay = lay


class ConfigStudioPage(QtWidgets.QWidget):
    """Unified Settings page: outline scroll-spy navigation, sliding controls & automatic live save."""

    def __init__(
        self,
        backend_getter: Callable[[], CockpitBackend],
        tokens: ThemeTokens,
        notify: Callable[[str, str], None],
        on_state_mutated: Callable[[], None],
        *,
        prefs_getter: Callable[[], GuiPreferences] | None = None,
        on_apply_prefs: Callable[[GuiPreferences], None] | None = None,
        on_copy_debug: Callable[[], None] | None = None,
        on_purge_traces: Callable[[], None] | None = None,
        motion: MotionConfig | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_backend = backend_getter
        self._tokens = tokens
        self._notify = notify
        self._on_mutated = on_state_mutated
        self._get_prefs = prefs_getter
        self._on_apply_prefs = on_apply_prefs
        self._on_copy_debug = on_copy_debug
        self._on_purge_traces = on_purge_traces
        self._motion = motion or MotionConfig()
        self._loading = False
        self._sections: dict[str, QtWidgets.QWidget] = {}
        self._outline_btns: dict[str, QtWidgets.QPushButton] = {}
        self._segmented_controls: list[SegmentedControl] = []
        self._file_pickers: list[_FilePickerField] = []
        self._scroll_anim: QtCore.QPropertyAnimation | None = None
        self._programmatic_scroll = False
        self._last_loaded_opts: dict[str, Any] = {}

        self._auto_apply_timer = QtCore.QTimer(self)
        self._auto_apply_timer.setSingleShot(True)
        self._auto_apply_timer.setInterval(300)
        self._auto_apply_timer.timeout.connect(self._apply_live_auto)

        self._build_ui()
        self.sync_preferences_from_app()
        self._wire_auto_apply()
        self.load_from_backend()

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(12)

        # Clean header
        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(12)
        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(2)
        title = QtWidgets.QLabel("Settings", self)
        title.setObjectName("PageTitle")
        sub = QtWidgets.QLabel("Every change validates, saves, and applies live automatically.", self)
        sub.setObjectName("MutedLabel")
        title_col.addWidget(title)
        title_col.addWidget(sub)
        hdr.addLayout(title_col, 1)
        root.addLayout(hdr)

        # Two-pane outline + full-width scrollable content with pinned search bar flush above cards
        split = QtWidgets.QHBoxLayout()
        split.setSpacing(14)

        self.outline_frame = QtWidgets.QFrame(self)
        self.outline_frame.setObjectName("SettingsOutline")
        self.outline_frame.setMinimumWidth(196)
        self.outline_frame.setMaximumWidth(216)
        out_lay = QtWidgets.QVBoxLayout(self.outline_frame)
        out_lay.setContentsMargins(8, 10, 8, 10)
        out_lay.setSpacing(3)
        out_hdr = QtWidgets.QLabel("SECTIONS", self.outline_frame)
        out_hdr.setObjectName("SectionEyebrow")
        out_hdr.setContentsMargins(8, 0, 0, 6)
        out_lay.addWidget(out_hdr)

        for key, label in OUTLINE_SECTIONS:
            btn = QtWidgets.QPushButton(qt_text(label), self.outline_frame)
            btn.setObjectName("OutlineItemBtn")
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.setProperty("active", key == "appearance")
            btn.clicked.connect(lambda _c=False, k=key: self.scroll_to_section(k))
            out_lay.addWidget(btn)
            self._outline_btns[key] = btn
        out_lay.addStretch(1)
        split.addWidget(self.outline_frame, 0, QtCore.Qt.AlignmentFlag.AlignTop)

        content_col = QtWidgets.QVBoxLayout()
        content_col.setContentsMargins(0, 0, 0, 0)
        content_col.setSpacing(10)

        search_row = QtWidgets.QHBoxLayout()
        search_row.setContentsMargins(0, 0, 0, 0)
        search_row.setSpacing(8)
        self.settings_search_edit = QtWidgets.QLineEdit(self)
        self.settings_search_edit.setPlaceholderText("Search settings… (Ctrl+F)")
        self.settings_search_edit.setMinimumWidth(260)
        self.settings_search_edit.setMaximumWidth(420)
        attach_search_icon(self.settings_search_edit, self._tokens)
        self.settings_search_edit.textChanged.connect(self._filter_settings_sections)
        search_row.addWidget(self.settings_search_edit, 1)
        search_row.addStretch(1)
        content_col.addLayout(search_row)

        self.scroll_area = QtWidgets.QScrollArea(self)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.scroll_area.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)
        self.scroll_area.verticalScrollBar().sliderPressed.connect(self._cancel_scroll_anim)
        self.scroll_area.viewport().installEventFilter(self)

        self._scroll_body = QtWidgets.QWidget()
        self._scroll_body.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        self.scroll_area.setWidget(self._scroll_body)
        self._content_lay = QtWidgets.QVBoxLayout(self._scroll_body)
        self._content_lay.setContentsMargins(0, 0, 8, 24)
        self._content_lay.setSpacing(14)

        builders: list[tuple[str, Callable[[], QtWidgets.QWidget]]] = [
            ("appearance", self._build_appearance_section),
            ("command_palette", self._build_command_palette_section),
            ("search", self._build_search_section),
            ("session", self._build_session_section),
            ("rehearsal", self._build_rehearsal_section),
            ("deck", self._build_deck_section),
            ("display", self._build_display_section),
            ("input", self._build_input_section),
            ("security", self._build_security_section),
            ("access", self._build_access_section),
            ("network", self._build_network_section),
            ("encryption", self._build_encryption_section),
            ("privacy", self._build_privacy_section),
            ("diagnostics", self._build_diagnostics_section),
            ("config_file", self._build_config_file_section),
        ]
        for key, builder in builders:
            section_widget = builder()
            section_widget.setMaximumWidth(980)
            section_widget.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Expanding,
                QtWidgets.QSizePolicy.Policy.Maximum,
            )
            self._sections[key] = section_widget
            self._content_lay.addWidget(section_widget)
        self._content_lay.addStretch(1)

        content_col.addWidget(self.scroll_area, 1)
        split.addLayout(content_col, 1)
        root.addLayout(split, 1)

    @staticmethod
    def _make_form_layout() -> QtWidgets.QFormLayout:
        form = QtWidgets.QFormLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(14)
        form.setLabelAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
        form.setFormAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop)
        return form

    @staticmethod
    def _add_form_row(
        form: QtWidgets.QFormLayout,
        label_text: str,
        field: QtWidgets.QWidget | QtWidgets.QLayout,
        parent: QtWidgets.QWidget,
        *,
        hint: str = "",
    ) -> None:
        lbl = QtWidgets.QLabel(label_text, parent)
        lbl.setFixedWidth(LABEL_COL_WIDTH)
        lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
        if hint:
            wrap = QtWidgets.QHBoxLayout()
            wrap.setContentsMargins(0, 0, 0, 0)
            wrap.setSpacing(8)
            if isinstance(field, QtWidgets.QLayout):
                wrap.addLayout(field)
            else:
                wrap.addWidget(field, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)
            wrap.addWidget(HelpHintButton(hint, parent), 0, QtCore.Qt.AlignmentFlag.AlignVCenter)
            wrap.addStretch(1)
            form.addRow(lbl, wrap)
        else:
            form.addRow(lbl, field)

    def _make_segmented(
        self,
        options: tuple[tuple[str, str], ...],
        parent: QtWidgets.QWidget | None = None,
        *,
        icons: dict[str, str] | None = None,
    ) -> SegmentedControl:
        seg = SegmentedControl(options, self._motion, self._tokens, parent, icons=icons)
        self._segmented_controls.append(seg)
        return seg

    def _build_appearance_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Appearance",
            "Theme, typography scale, motion, startup behavior, tray, and developer tools.",
        )
        form = self._make_form_layout()

        self.ui_profile_seg = self._make_segmented(UI_PROFILE_OPTIONS, card)
        cap_field(self.ui_profile_seg, 260)

        self.theme_seg = self._make_segmented(THEME_OPTIONS, card)
        cap_field(self.theme_seg, 460)

        self.font_size_combo = StyledComboBox(card, min_width=140, max_width=185)
        for px in range(11, 19):
            label = f"{px} px (Default)" if px == DEFAULT_UI_FONT_SIZE else f"{px} px"
            self.font_size_combo.addItem(label, px)

        self.language_combo = StyledComboBox(card, min_width=160, max_width=220)
        for code, lbl in LANGUAGE_LABELS:
            self.language_combo.addItem(lbl, code)

        self._add_form_row(
            form,
            "Home Layout Profile:",
            self.ui_profile_seg,
            card,
            hint="Simple keeps Home minimal with only essential controls and a large QR code. "
            "Advanced adds a collapsible Session Actions menu on Home.",
        )
        self._add_form_row(form, "Theme:", self.theme_seg, card)
        self._add_form_row(form, "Interface Language:", self.language_combo, card)
        self._add_form_row(form, "UI Font Size:", self.font_size_combo, card)
        card.body_layout.addLayout(form)

        # Clean, scannable sub-groups for Appearance toggles (no ragged multi-row wrapping)
        self.auto_start_chk = ToggleSwitch(
            "Start server automatically on launch", card, motion=self._motion
        )
        self.auto_start_chk.setChecked(True)
        self.close_tray_chk = ToggleSwitch("Minimize to tray on window close", card, motion=self._motion)
        self.native_titlebar_chk = ToggleSwitch("Use native OS title bar", card, motion=self._motion)
        self.smooth_scroll_chk = ToggleSwitch("Smooth inertial scrolling", card, motion=self._motion)
        self.reduce_motion_chk = ToggleSwitch("Reduce UI animations", card, motion=self._motion)
        self.dev_mode_chk = ToggleSwitch("Enable Dev Mode workbench", card, motion=self._motion)
        self.check_upd_chk = ToggleSwitch("Check GitHub Releases on startup", card, motion=self._motion)
        self.prerelease_chk = ToggleSwitch("Include pre-release builds", card, motion=self._motion)

        def _add_toggle_group(heading: str, switches: list[ToggleSwitch]) -> QtWidgets.QVBoxLayout:
            box = QtWidgets.QVBoxLayout()
            box.setContentsMargins(0, 6, 0, 2)
            box.setSpacing(8)
            sep = QtWidgets.QFrame(card)
            sep.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
            sep.setFixedHeight(1)
            sep.setObjectName("QaActionDivider")
            box.addWidget(sep)
            hdr = QtWidgets.QLabel(heading, card)
            hdr.setObjectName("MutedLabel")
            hdr_f = QtGui.QFont(hdr.font())
            hdr_f.setWeight(QtGui.QFont.Weight.DemiBold)
            hdr.setFont(hdr_f)
            box.addWidget(hdr)
            for sw in switches:
                box.addWidget(sw)
            card.body_layout.addLayout(box)
            return box

        _add_toggle_group(
            "Window & Startup",
            [self.auto_start_chk, self.close_tray_chk, self.native_titlebar_chk],
        )
        _add_toggle_group(
            "Motion & Input",
            [self.smooth_scroll_chk, self.reduce_motion_chk],
        )
        dev_upd_box = _add_toggle_group(
            "Developer & Updates",
            [self.dev_mode_chk, self.check_upd_chk],
        )
        self._prerelease_row = _AnimatedSettingRow(self._motion, field=self.prerelease_chk, parent=card)
        dev_upd_box.addWidget(self._prerelease_row)
        return card

    def _build_command_palette_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Command Palette",
            "Customize what appears inside the Ctrl+K quick launcher and how commands are matched.",
        )
        form = self._make_form_layout()
        self.palette_search_mode_seg = self._make_segmented(SEARCH_MODE_OPTIONS, card)
        cap_field(self.palette_search_mode_seg, 260)
        self._add_form_row(
            form,
            "Palette Search Mode:",
            self.palette_search_mode_seg,
            card,
            hint="Fuzzy uses smart word-aware matching (e.g. 'rot tok' -> Rotate Token). "
            "Regular matches exact case-insensitive words.",
        )
        card.body_layout.addLayout(form)

        toggles_flow = FlowContainer(h_spacing=20, v_spacing=8, parent=card)
        self.palette_settings_chk = ToggleSwitch(
            "Include Settings sections (/)", toggles_flow, motion=self._motion
        )
        self.palette_settings_chk.setChecked(True)
        self.palette_moderation_chk = ToggleSwitch(
            "Include client moderation actions (@)", toggles_flow, motion=self._motion
        )
        self.palette_moderation_chk.setChecked(True)
        toggles_flow.add_widget(self.palette_settings_chk)
        toggles_flow.add_widget(self.palette_moderation_chk)
        card.body_layout.addWidget(toggles_flow)
        return card

    def _build_search_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Search",
            "Choose the default matching mode for Clients and Logs search bars (you can also switch live beside each search box).",
        )
        form = self._make_form_layout()
        self.search_mode_seg = self._make_segmented(SEARCH_MODE_OPTIONS, card)
        cap_field(self.search_mode_seg, 260)
        self._add_form_row(form, "Default Search Mode:", self.search_mode_seg, card)
        card.body_layout.addLayout(form)
        return card

    def _build_session_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Session Mode",
            "Active remote mode, custom page title, browser tab title behavior, and Live Audience Q&A.",
        )
        form = self._make_form_layout()

        self.mode_seg = self._make_segmented(MODE_OPTIONS, card, icons=MODE_ICONS)
        cap_field(self.mode_seg, 540)
        self.title_edit = QtWidgets.QLineEdit(card)
        self.title_edit.setPlaceholderText("e.g. Q3 Keynote")
        self.title_edit.setMinimumWidth(240)
        cap_field(self.title_edit, 360)
        self.auto_title_combo = StyledComboBox(card, min_width=190, max_width=250)
        for key, label in AUTO_TITLE_OPTIONS:
            self.auto_title_combo.addItem(label, key)

        self._add_form_row(form, "Remote Mode:", self.mode_seg, card)
        self._add_form_row(
            form,
            "Auto Tab Title:",
            self.auto_title_combo,
            card,
            hint="Controls the browser tab title on connected devices: Off (default), Deck Title, Slide Title, Auto (Deck + Slide), or Custom.",
        )
        card.body_layout.addLayout(form)

        self._custom_title_row = _AnimatedSettingRow(
            self._motion,
            label="Session Title:",
            field=self.title_edit,
            hint="Custom page header and browser tab title shown on connected phones, tablets, and desktops.",
            parent=card,
        )
        card.body_layout.addWidget(self._custom_title_row)

        self.qa_chk = ToggleSwitch(qt_text("Enable Live Audience Q&A"), card, motion=self._motion)
        self._qa_row = _AnimatedSettingRow(
            self._motion,
            field=self.qa_chk,
            hint="Available in Presentation Multi-Client mode so audience members can submit and upvote questions.",
            parent=card,
        )
        card.body_layout.addWidget(self._qa_row)

        self.audio_stream_chk = ToggleSwitch("Enable Host Audio Stream", card, motion=self._motion)
        self._audio_stream_row = _AnimatedSettingRow(
            self._motion,
            field=self.audio_stream_chk,
            hint="Streams live host desktop audio over LAN in Media and Remote modes (also powers the live Media spectrogram).",
            parent=card,
        )
        card.body_layout.addWidget(self._audio_stream_row)
        return card

    def _build_rehearsal_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Rehearsal",
            "Configure target talk duration, per-slide soft warnings, wrap-up threshold, and Q&A timer freeze. "
            "Start or pause live rehearsal tracking from the Web Admin Console on your client device.",
        )
        self.rehearsal_chk = ToggleSwitch("Enable Rehearsal timing mode", card, motion=self._motion)
        card.body_layout.addWidget(self.rehearsal_chk)

        self.target_min_spin = StyledDoubleSpinBox(card)
        self.target_min_spin.setRange(0.0, 360.0)
        self.target_min_spin.setSingleStep(1.0)
        self.target_min_spin.setSpecialValueText("No target")
        self.target_min_spin.setSuffix(" min")
        cap_field(self.target_min_spin, 160)

        self.slide_warn_spin = StyledSpinBox(card)
        self.slide_warn_spin.setRange(0, 3600)
        self.slide_warn_spin.setSingleStep(15)
        self.slide_warn_spin.setSpecialValueText("Off")
        self.slide_warn_spin.setSuffix(" s")
        cap_field(self.slide_warn_spin, 160)

        self.wrap_up_spin = StyledSpinBox(card)
        self.wrap_up_spin.setRange(10, 600)
        self.wrap_up_spin.setSingleStep(10)
        self.wrap_up_spin.setValue(60)
        self.wrap_up_spin.setSuffix(" s")
        cap_field(self.wrap_up_spin, 160)

        self.freeze_qa_chk = ToggleSwitch(
            qt_text("Freeze rehearsal timer during Q&A"), card, motion=self._motion
        )

        self._target_min_row = _AnimatedSettingRow(
            self._motion,
            label="Target Duration:",
            field=self.target_min_spin,
            hint="Total target length for your talk; timeline segments past this limit are flagged as Overtime.",
            parent=card,
        )
        self._slide_warn_row = _AnimatedSettingRow(
            self._motion,
            label="Per-Slide Warning:",
            field=self.slide_warn_spin,
            hint="Optional soft pacing alert when staying on a single slide longer than this many seconds.",
            parent=card,
        )
        self._wrap_up_row = _AnimatedSettingRow(
            self._motion,
            label="Wrap-Up Notice:",
            field=self.wrap_up_spin,
            hint="Flashes a subtle wrap-up cue on the presenter phone when this many seconds remain before Target Duration.",
            parent=card,
        )
        self._freeze_qa_row = _AnimatedSettingRow(
            self._motion,
            field=self.freeze_qa_chk,
            parent=card,
        )
        for row in (
            self._target_min_row,
            self._slide_warn_row,
            self._wrap_up_row,
            self._freeze_qa_row,
        ):
            card.body_layout.addWidget(row)
        return card

    def _build_deck_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Deck",
            "Load a .pptx, .odp, or .pdf deck for slide thumbnails, speaker notes, and hot-reload sync.",
        )
        form = self._make_form_layout()

        deck_row = QtWidgets.QHBoxLayout()
        deck_row.setSpacing(6)
        self._deck_picker = _FilePickerField(
            "Browse Deck",
            self._tokens,
            on_browse=self._browse_deck,
            empty_text="Auto-discover open deck",
            parent=card,
        )
        self._file_pickers.append(self._deck_picker)
        self.deck_edit = self._deck_picker.backing_edit
        load_deck_btn = QtWidgets.QPushButton("Load Live", card)
        load_deck_btn.setObjectName("PrimaryBtn")
        load_deck_btn.clicked.connect(self._load_deck_live)
        deck_row.addWidget(self._deck_picker)
        deck_row.addWidget(load_deck_btn)
        deck_row.addStretch(1)

        self.slide_spin = StyledSpinBox(card)
        self.slide_spin.setRange(1, 9999)
        cap_field(self.slide_spin, 120)

        self.jump_mode_seg = self._make_segmented(JUMP_OPTIONS, card)
        cap_field(self.jump_mode_seg, 320)

        self._add_form_row(form, "Deck File:", deck_row, card)
        self._add_form_row(form, "Initial Slide:", self.slide_spin, card)
        self._add_form_row(
            form,
            "Slide Jump Method:",
            self.jump_mode_seg,
            card,
            hint="Digits + Enter types the slide number directly (PowerPoint/LibreOffice); Relative Steps presses Left/Right arrows.",
        )
        card.body_layout.addLayout(form)
        return card

    def _build_display_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Display",
            "Target capture monitor, live previews, and click-through ink overlay.",
        )
        form = self._make_form_layout()

        self.monitor_combo = StyledComboBox(card, min_width=170, max_width=290)
        self.monitor_combo.addItem("Auto (Active / Primary)", "auto")
        self.monitor_combo.addItem("Primary Monitor", "primary")

        self._add_form_row(form, "Target Monitor:", self.monitor_combo, card)
        card.body_layout.addLayout(form)

        chk_flow = FlowContainer(h_spacing=20, v_spacing=8, parent=card)
        self.enable_preview_chk = ToggleSwitch(
            "Enable live desktop previews", chk_flow, motion=self._motion
        )
        self.enable_preview_chk.setChecked(True)
        self.enable_overlay_chk = ToggleSwitch(
            "Enable screen laser and ink overlay", chk_flow, motion=self._motion
        )
        self.enable_overlay_chk.setChecked(True)
        chk_flow.add_widget(self.enable_preview_chk)
        chk_flow.add_widget(self.enable_overlay_chk)
        card.body_layout.addWidget(chk_flow)
        return card

    def _build_input_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Input Backend",
            "OS keyboard/mouse injection driver and automatic Linux helper daemon management.",
        )
        form = self._make_form_layout()
        self.backend_combo = StyledComboBox(card, min_width=140, max_width=210)
        self.backend_combo.addItems(list(AVAILABLE_BACKENDS))
        self._add_form_row(form, "Input Backend:", self.backend_combo, card)
        card.body_layout.addLayout(form)

        chk_row = QtWidgets.QHBoxLayout()
        chk_row.setSpacing(22)
        self.auto_daemon_chk = ToggleSwitch(
            "Auto-start backend helper daemon when needed", card, motion=self._motion
        )
        self.auto_daemon_chk.setChecked(True)
        chk_row.addWidget(self.auto_daemon_chk)
        chk_row.addStretch(1)
        card.body_layout.addLayout(chk_row)
        return card

    def _build_security_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Security",
            "Admin authentication mode, Join PIN, admin transfer password, and custom session token.",
        )
        form = self._make_form_layout()

        self.admin_mode_seg = self._make_segmented(ADMIN_AUTH_OPTIONS, card)
        cap_field(self.admin_mode_seg, 360)

        self.admin_pass_edit = QtWidgets.QLineEdit(card)
        self.admin_pass_edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.admin_pass_edit.setPlaceholderText("4+ characters")
        self.admin_pass_edit.setMinimumWidth(220)
        cap_field(self.admin_pass_edit, 320)

        self.pin_enable_btn = QtWidgets.QPushButton("Enable PIN", card)
        self.pin_enable_btn.setObjectName("ChipBtn")
        self.pin_enable_btn.setIcon(get_icon("lock", color=self._tokens.text))
        self.pin_enable_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.pin_enable_btn.clicked.connect(self._toggle_join_pin)

        # Animated inline wrapper beside Enable/Disable PIN button
        self._pin_input_wrap = QtWidgets.QWidget(card)
        self._pin_input_wrap.setMaximumWidth(0)
        self._pin_input_wrap.setVisible(False)
        pin_in_lay = QtWidgets.QHBoxLayout(self._pin_input_wrap)
        pin_in_lay.setContentsMargins(0, 0, 0, 0)
        pin_in_lay.setSpacing(6)

        self.join_pin_edit = QtWidgets.QLineEdit(self._pin_input_wrap)
        self.join_pin_edit.setPlaceholderText("4-8 chars")
        self.join_pin_edit.setMaxLength(8)
        self.join_pin_edit.setMinimumWidth(140)
        cap_field(self.join_pin_edit, 170)

        self.pin_random_btn = QtWidgets.QPushButton("Random", self._pin_input_wrap)
        self.pin_random_btn.setObjectName("ChipBtn")
        self.pin_random_btn.setIcon(get_icon("refresh", color=self._tokens.text))
        self.pin_random_btn.setToolTip("Generate a new random Join PIN")
        self.pin_random_btn.clicked.connect(self._generate_random_pin)
        pin_in_lay.addWidget(self.join_pin_edit)
        pin_in_lay.addWidget(self.pin_random_btn)

        # Compatibility alias for callers/tests inspecting pin_clear_btn
        self.pin_clear_btn = self.pin_enable_btn
        self._pin_anim: QtCore.QPropertyAnimation | None = None

        pin_row = QtWidgets.QHBoxLayout()
        pin_row.setContentsMargins(0, 0, 0, 0)
        pin_row.setSpacing(8)
        pin_row.addWidget(self.pin_enable_btn)
        pin_row.addWidget(self._pin_input_wrap)
        pin_row.addStretch(1)

        self.transfer_pass_edit = QtWidgets.QLineEdit(card)
        self.transfer_pass_edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.transfer_pass_edit.setPlaceholderText("Optional password")
        self.transfer_pass_edit.setMinimumWidth(220)
        cap_field(self.transfer_pass_edit, 320)

        self.transfer_timeout_spin = StyledSpinBox(card)
        self.transfer_timeout_spin.setRange(5, 300)
        self.transfer_timeout_spin.setValue(30)
        self.transfer_timeout_spin.setSuffix(" s")
        cap_field(self.transfer_timeout_spin, 130)

        self.token_edit = QtWidgets.QLineEdit(card)
        self.token_edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText("Auto-generated if blank")
        self.token_edit.setMinimumWidth(240)
        cap_field(self.token_edit, 320)

        self._add_form_row(form, "Admin Auth:", self.admin_mode_seg, card)
        self._add_form_row(
            form,
            "Join PIN:",
            pin_row,
            card,
            hint="Optional 4-8 character PIN required for new phones/tablets to join the room. Leave blank to disable.",
        )
        self._add_form_row(
            form,
            "Session Token:",
            self.token_edit,
            card,
            hint="Custom secret URL token. Leave blank to keep Slider's cryptographically generated session token.",
        )
        card.body_layout.addLayout(form)

        self._admin_pass_row = _AnimatedSettingRow(
            self._motion,
            label="Admin Password:",
            field=self.admin_pass_edit,
            hint="Password (at least 4 characters) required to unlock the Web Admin Console in Password mode.",
            parent=card,
        )
        self._admin_pass_hint = QtWidgets.QLabel(
            "Enter an admin password (at least 4 characters) to finish switching to Password mode.",
            card,
        )
        self._admin_pass_hint.setObjectName("MutedLabel")
        self._admin_pass_hint.setContentsMargins(LABEL_COL_WIDTH + 10, 0, 0, 2)
        self._admin_pass_hint.setVisible(False)
        self._transfer_pass_row = _AnimatedSettingRow(
            self._motion,
            label="Transfer Password:",
            field=self.transfer_pass_edit,
            hint="Optional extra password required before another device can request Admin role handoff.",
            parent=card,
        )
        self._transfer_timeout_row = _AnimatedSettingRow(
            self._motion,
            label="Transfer Timeout:",
            field=self.transfer_timeout_spin,
            hint="Seconds the current Admin has to approve or decline an incoming Admin handoff request before it expires.",
            parent=card,
        )
        card.body_layout.addWidget(self._admin_pass_row)
        card.body_layout.addWidget(self._admin_pass_hint)
        card.body_layout.addWidget(self._transfer_pass_row)
        card.body_layout.addWidget(self._transfer_timeout_row)
        return card

    def _build_access_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Room Access",
            "Single-client vs multi-client policy, persistent trusted MAC store, and reverse proxies.",
        )
        form = self._make_form_layout()

        self.room_mode_seg = self._make_segmented(ROOM_ACCESS_OPTIONS, card)
        cap_field(self.room_mode_seg, 360)

        self.join_policy_combo = StyledComboBox(card, min_width=135, max_width=210)
        for key, lbl in POLICY_OPTIONS:
            self.join_policy_combo.addItem(lbl, key)

        self._trust_store_picker = _FilePickerField(
            "Choose File",
            self._tokens,
            on_browse=self._browse_trust_store,
            empty_text="Default OS config path",
            parent=card,
        )
        self._file_pickers.append(self._trust_store_picker)
        self.trust_store_edit = self._trust_store_picker.backing_edit

        self.trusted_proxies_edit = QtWidgets.QLineEdit(card)
        self.trusted_proxies_edit.setPlaceholderText("e.g. 127.0.0.1, 10.0.0.0/8")
        self.trusted_proxies_edit.setMinimumWidth(260)
        cap_field(self.trusted_proxies_edit, 380)

        self._add_form_row(form, "Room Access:", self.room_mode_seg, card)
        self._add_form_row(
            form,
            "Trusted Proxies:",
            self.trusted_proxies_edit,
            card,
            hint="Optional reverse-proxy IPs/CIDRs allowed to supply X-Forwarded-For client addresses (leave blank on direct LAN).",
        )
        card.body_layout.addLayout(form)

        chk_row = QtWidgets.QHBoxLayout()
        chk_row.setSpacing(22)
        self.use_trust_store_chk = ToggleSwitch(
            "Persist trusted MAC devices on disk", card, motion=self._motion
        )
        self.use_trust_store_chk.setChecked(True)
        chk_row.addWidget(self.use_trust_store_chk)
        chk_row.addStretch(1)
        card.body_layout.addLayout(chk_row)

        self._join_policy_row = _AnimatedSettingRow(
            self._motion,
            label="New Joiners Policy:",
            field=self.join_policy_combo,
            parent=card,
        )
        self._trust_store_row = _AnimatedSettingRow(
            self._motion,
            label="Trust Store Path:",
            field=self._trust_store_picker,
            hint="Optional custom JSON file for persisting trusted MAC addresses across sessions.",
            parent=card,
        )
        card.body_layout.addWidget(self._join_policy_row)
        card.body_layout.addWidget(self._trust_store_row)
        return card

    def _build_network_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Network",
            "Bind address, port, mDNS (.local) advertisement, and automatic session firewall rules.",
        )
        form = self._make_form_layout()

        self.host_edit = QtWidgets.QLineEdit(DEFAULT_HOST, card)
        cap_field(self.host_edit, 220)
        self.port_spin = StyledSpinBox(card)
        self.port_spin.setRange(0, 65535)
        self.port_spin.setValue(DEFAULT_PORT)
        cap_field(self.port_spin, 130)
        self.mdns_name_edit = QtWidgets.QLineEdit("slider", card)
        cap_field(self.mdns_name_edit, 220)

        self._add_form_row(form, "Bind Host:", self.host_edit, card)
        card.body_layout.addLayout(form)

        self._port_row = _AnimatedSettingRow(
            self._motion,
            label="Listen Port:",
            field=self.port_spin,
            parent=card,
        )
        card.body_layout.addWidget(self._port_row)

        toggles_flow = FlowContainer(h_spacing=20, v_spacing=8, parent=card)
        self.random_port_chk = ToggleSwitch(
            "Use randomized unused high port", toggles_flow, motion=self._motion
        )
        self.enable_mdns_chk = ToggleSwitch(
            "Enable mDNS (.local) LAN discovery", toggles_flow, motion=self._motion
        )
        self.enable_mdns_chk.setChecked(False)
        self.enable_mdns_chk.setVisible(False)
        self.no_firewall_chk = ToggleSwitch(
            "Skip automatic firewall rule check", toggles_flow, motion=self._motion
        )
        toggles_flow.add_widget(self.random_port_chk)
        toggles_flow.add_widget(self.no_firewall_chk)
        card.body_layout.addWidget(toggles_flow)

        self._mdns_name_row = _AnimatedSettingRow(
            self._motion,
            label="mDNS Hostname:",
            field=self.mdns_name_edit,
            hint="Advertises the server on your local Wi-Fi as http(s)://<hostname>.local when mDNS discovery is enabled.",
            parent=card,
        )
        self._mdns_name_row.setVisible(False)
        card.body_layout.addWidget(self._mdns_name_row)
        return card

    def _build_encryption_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "TLS Encryption",
            "Encrypt LAN HTTP & WebSocket traffic with Local CA or custom PEM certificates. "
            "Toggling TLS while the server is running takes effect after Stop Server → Start Server.",
        )
        self.tls_chk = ToggleSwitch("Enable HTTPS / WSS encryption (TLS)", card, motion=self._motion)
        card.body_layout.addWidget(self.tls_chk)

        self._tls_cert_picker = _FilePickerField(
            "Load Cert",
            self._tokens,
            on_browse=self._browse_tls_cert,
            empty_text="Auto Local CA cert",
            icon_name="shield",
            parent=card,
        )
        self._file_pickers.append(self._tls_cert_picker)
        self.tls_cert_edit = self._tls_cert_picker.backing_edit

        self._tls_key_picker = _FilePickerField(
            "Load Key",
            self._tokens,
            on_browse=self._browse_tls_key,
            empty_text="Auto Local CA key",
            icon_name="key",
            parent=card,
        )
        self._file_pickers.append(self._tls_key_picker)
        self.tls_key_edit = self._tls_key_picker.backing_edit

        self._tls_cert_row = _AnimatedSettingRow(
            self._motion,
            label="Certificate PEM:",
            field=self._tls_cert_picker,
            hint="Optional custom PEM certificate chain; leave empty to use Slider's automatic Local LAN CA certificate.",
            parent=card,
        )
        self._tls_key_row = _AnimatedSettingRow(
            self._motion,
            label="Private Key PEM:",
            field=self._tls_key_picker,
            hint="Matching PEM private key for your custom TLS certificate.",
            parent=card,
        )
        self._tls_pem_hint = QtWidgets.QLabel(
            "Provide both Certificate PEM and Private Key PEM paths to use a custom certificate.",
            card,
        )
        self._tls_pem_hint.setObjectName("MutedLabel")
        self._tls_pem_hint.setContentsMargins(LABEL_COL_WIDTH + 10, 0, 0, 2)
        self._tls_pem_hint.setVisible(False)
        card.body_layout.addWidget(self._tls_cert_row)
        card.body_layout.addWidget(self._tls_key_row)
        card.body_layout.addWidget(self._tls_pem_hint)
        return card

    def _build_privacy_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Privacy",
            "Data auto-purge on exit, public-PC zero-trace mode, and complete local trace erasure.",
        )
        toggles_flow = FlowContainer(h_spacing=20, v_spacing=8, parent=card)
        self.purge_exit_chk = ToggleSwitch(
            qt_text("Auto-wipe Q&A, logs, and strokes on exit"),
            toggles_flow,
            motion=self._motion,
        )
        self.ephemeral_chk = ToggleSwitch(
            "Public-PC zero-trace mode (no disk writes)", toggles_flow, motion=self._motion
        )
        toggles_flow.add_widget(self.purge_exit_chk)
        toggles_flow.add_widget(self.ephemeral_chk)
        card.body_layout.addWidget(toggles_flow)

        act_row = QtWidgets.QHBoxLayout()
        act_row.setSpacing(10)
        self.purge_traces_btn = QtWidgets.QPushButton("Purge Local Traces", card)
        self.purge_traces_btn.setObjectName("DangerBtn")
        self.purge_traces_btn.setIcon(get_icon("trash", color=self._tokens.err_text))
        if self._on_purge_traces is not None:
            self.purge_traces_btn.clicked.connect(self._on_purge_traces)
        act_row.addWidget(self.purge_traces_btn)
        act_row.addStretch(1)
        card.body_layout.addLayout(act_row)
        return card

    def _build_diagnostics_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Logging & Diagnostics",
            "Structured log verbosity, event tracing, and sanitized debug summary copy (secrets stripped).",
        )
        form = self._make_form_layout()
        self.log_level_combo = StyledComboBox(card, min_width=135, max_width=210)
        for key, lbl in LOG_LEVEL_OPTIONS:
            self.log_level_combo.addItem(lbl, key)

        self._log_file_picker = _FilePickerField(
            "Save Log As",
            self._tokens,
            on_browse=self._browse_log_file,
            empty_text="In-memory ring buffer only",
            parent=card,
        )
        self._file_pickers.append(self._log_file_picker)
        self.log_file_edit = self._log_file_picker.backing_edit

        self._add_form_row(form, "Console Log Level:", self.log_level_combo, card)
        self._add_form_row(
            form,
            "Log File:",
            self._log_file_picker,
            card,
            hint="Optional destination file for structured rotating server logs (secrets and tokens are always redacted).",
        )
        card.body_layout.addLayout(form)

        trace_row = QtWidgets.QHBoxLayout()
        trace_row.setSpacing(8)
        self.trace_events_chk = ToggleSwitch(
            "Trace SSE / WebSocket events in logs", card, motion=self._motion
        )
        trace_row.addWidget(self.trace_events_chk)
        trace_row.addWidget(
            HelpHintButton(
                "Logs real-time Server-Sent Events and WebSocket control frames for debugging connection or sync issues.",
                card,
            )
        )
        trace_row.addStretch(1)
        card.body_layout.addLayout(trace_row)

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(10)

        self.copy_debug_btn = QtWidgets.QPushButton("Copy Sanitized Debug", card)
        self.copy_debug_btn.setObjectName("ChipBtn")
        self.copy_debug_btn.setIcon(get_icon("bug", color=self._tokens.text))
        if self._on_copy_debug is not None:
            self.copy_debug_btn.clicked.connect(self._on_copy_debug)

        row.addWidget(self.copy_debug_btn)
        row.addStretch(1)
        card.body_layout.addLayout(row)
        return card

    def _build_config_file_section(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Config File",
            "Save your current settings to a portable .json/.toml file or load and automatically validate an existing config.",
        )
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        self._config_file_picker = _FilePickerField(
            "Load Config",
            self._tokens,
            on_browse=self._browse_config_file,
            empty_text="No config file loaded",
            parent=card,
        )
        self._file_pickers.append(self._config_file_picker)
        self.config_file_edit = self._config_file_picker.backing_edit
        self.save_config_btn = QtWidgets.QPushButton("Save Config", card)
        self.save_config_btn.setObjectName("ChipBtn")
        self.save_config_btn.setIcon(get_icon("save", color=self._tokens.text))
        self.save_config_btn.clicked.connect(self._save_config_file)
        row.addWidget(self._config_file_picker)
        row.addWidget(self.save_config_btn)
        row.addStretch(1)
        card.body_layout.addLayout(row)

        self.config_banner = QtWidgets.QFrame(card)
        self.config_banner.setObjectName("SubCard")
        self.config_banner.setVisible(False)
        b_lay = QtWidgets.QVBoxLayout(self.config_banner)
        b_lay.setContentsMargins(12, 8, 12, 8)
        b_lay.setSpacing(4)
        self.config_banner_lbl = QtWidgets.QLabel("", self.config_banner)
        self.config_banner_lbl.setWordWrap(True)
        b_lay.addWidget(self.config_banner_lbl)
        card.body_layout.addWidget(self.config_banner)

        # Hidden backing text buffer kept for compatibility
        self.config_output = QtWidgets.QPlainTextEdit(card)
        self.config_output.setReadOnly(True)
        self.config_output.setVisible(False)
        return card

    def set_layout_mode(self, mode: str) -> None:
        self.outline_frame.setVisible(mode != "compact")

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        for seg in self._segmented_controls:
            seg.set_theme(tokens)
        for picker in self._file_pickers:
            picker.set_theme(tokens)
        update_search_icon_theme(self.settings_search_edit, tokens)
        self.copy_debug_btn.setIcon(get_icon("bug", color=tokens.text))
        self.purge_traces_btn.setIcon(get_icon("trash", color=tokens.err_text))
        self.save_config_btn.setIcon(get_icon("save", color=tokens.text))
        self.pin_random_btn.setIcon(get_icon("refresh", color=tokens.text))
        self._sync_pin_controls(animate=False)

    def focus_search(self) -> None:
        self.settings_search_edit.setFocus()
        self.settings_search_edit.selectAll()

    def _filter_settings_sections(self, raw_query: str) -> None:
        q = (raw_query or "").strip().lower()
        first_match: str | None = None
        for key, label in OUTLINE_SECTIONS:
            sec = self._sections.get(key)
            btn = self._outline_btns.get(key)
            if sec is None:
                continue
            if not q:
                sec.setVisible(True)
                if btn is not None:
                    btn.setVisible(True)
                continue
            parts = [label.lower(), key.lower()]
            for child_lbl in sec.findChildren(QtWidgets.QLabel):
                txt = child_lbl.text().strip()
                if txt:
                    parts.append(txt.lower())
            for child_btn in sec.findChildren(QtWidgets.QAbstractButton):
                txt = child_btn.text().strip()
                if txt:
                    parts.append(txt.lower())
            matched = q in " ".join(parts)
            sec.setVisible(matched)
            if btn is not None:
                btn.setVisible(matched)
            if matched and first_match is None:
                first_match = key
        if first_match is not None:
            self._set_active_outline(first_match)
        self._sync_scroll_body_width()

    def _sync_scroll_body_width(self) -> None:
        vp_w = self.scroll_area.viewport().width()
        if vp_w > 60:
            self._scroll_body.setFixedWidth(vp_w)
            card_w = min(980, max(280, vp_w - 10))
            for sec in self._sections.values():
                sec.setFixedWidth(card_w)

    def _set_active_outline(self, key: str) -> None:
        for k, btn in self._outline_btns.items():
            want = k == key
            if bool(btn.property("active")) != want:
                btn.setProperty("active", want)
                btn.style().unpolish(btn)
                btn.style().polish(btn)

    def _cancel_scroll_anim(self) -> None:
        if self._scroll_anim is not None:
            self._scroll_anim.stop()
            self._scroll_anim = None
        self._programmatic_scroll = False

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if watched is self.scroll_area.viewport():
            if event.type() == QtCore.QEvent.Type.Wheel:
                self._cancel_scroll_anim()
            elif event.type() == QtCore.QEvent.Type.Resize:
                self._sync_scroll_body_width()
        return bool(super().eventFilter(watched, event))

    def scroll_to_section(self, key: str) -> None:
        target = self._sections.get(key)
        if target is None or target.isHidden():
            return
        self._set_active_outline(key)
        sb = self.scroll_area.verticalScrollBar()
        target_y = max(0, min(sb.maximum(), target.y() - 6))
        dur = self._motion.duration(220)
        if dur <= 0:
            self._programmatic_scroll = True
            try:
                sb.setValue(target_y)
            finally:
                self._programmatic_scroll = False
            return
        if self._scroll_anim is not None:
            self._scroll_anim.stop()
        self._programmatic_scroll = True
        anim = QtCore.QPropertyAnimation(sb, b"value", self)
        anim.setDuration(dur)
        anim.setStartValue(sb.value())
        anim.setEndValue(target_y)
        anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        def _done() -> None:
            self._programmatic_scroll = False

        anim.finished.connect(_done)
        self._scroll_anim = anim
        anim.start()

    def _on_scroll_changed(self, value: int) -> None:
        if self._programmatic_scroll:
            return
        sb = self.scroll_area.verticalScrollBar()
        visible_keys = [
            k
            for k, _lbl in OUTLINE_SECTIONS
            if (w := self._sections.get(k)) is not None and not w.isHidden()
        ]
        if not visible_keys:
            return
        if sb.maximum() > 0 and value >= sb.maximum() - 4:
            self._set_active_outline(visible_keys[-1])
            return
        best_key = visible_keys[0]
        for key in visible_keys:
            w = self._sections.get(key)
            if w is not None and w.y() <= value + 40:
                best_key = key
        self._set_active_outline(best_key)

    def show_appearance_tab(self) -> None:
        self.scroll_to_section("appearance")

    def _focus_pin_edit(self) -> None:
        self.join_pin_edit.setFocus()
        self.join_pin_edit.selectAll()

    def _on_join_pin_finished(self) -> None:
        self._sync_pin_controls(animate=True)
        self._schedule_auto_apply(immediate=False)

    def _toggle_join_pin(self) -> None:
        if self.join_pin_edit.text().strip():
            self._clear_join_pin()
        else:
            self._generate_random_pin()
            QtCore.QTimer.singleShot(180, self._focus_pin_edit)

    def _sync_pin_controls(self, *, animate: bool = True) -> None:
        active = bool(self.join_pin_edit.text().strip())
        if active:
            self.pin_enable_btn.setText("Disable PIN")
            self.pin_enable_btn.setObjectName("DangerBtn")
            self.pin_enable_btn.setIcon(get_icon("lock", color=self._tokens.err_text))
        else:
            self.pin_enable_btn.setText("Enable PIN")
            self.pin_enable_btn.setObjectName("ChipBtn")
            self.pin_enable_btn.setIcon(get_icon("lock", color=self._tokens.text))
        self.pin_enable_btn.style().unpolish(self.pin_enable_btn)
        self.pin_enable_btn.style().polish(self.pin_enable_btn)

        target_w = 290 if active else 0
        dur = self._motion.duration(180) if (animate and not self._loading) else 0
        if self._pin_anim is not None:
            self._pin_anim.stop()
            self._pin_anim = None
        if dur <= 0:
            self._pin_input_wrap.setMaximumWidth(target_w)
            self._pin_input_wrap.setVisible(active)
            return
        if active:
            self._pin_input_wrap.setVisible(True)
        anim = QtCore.QPropertyAnimation(self._pin_input_wrap, b"maximumWidth", self)
        anim.setDuration(dur)
        anim.setStartValue(
            self._pin_input_wrap.maximumWidth() if self._pin_input_wrap.isVisible() else 0
        )
        anim.setEndValue(target_w)
        anim.setEasingCurve(
            QtCore.QEasingCurve.Type.OutCubic if active else QtCore.QEasingCurve.Type.InCubic
        )

        def _done() -> None:
            if not bool(self.join_pin_edit.text().strip()):
                self._pin_input_wrap.setVisible(False)

        anim.finished.connect(_done)
        self._pin_anim = anim
        anim.start()

    def _generate_random_pin(self) -> None:
        self.join_pin_edit.setText(generate_join_pin())
        self._sync_pin_controls(animate=True)
        self._schedule_auto_apply(immediate=True)

    def _clear_join_pin(self) -> None:
        self.join_pin_edit.clear()
        self._sync_pin_controls(animate=True)
        self._schedule_auto_apply(immediate=True)

    def _wire_auto_apply(self) -> None:
        # Desktop preferences apply & persist immediately
        self.ui_profile_seg.selectionChanged.connect(lambda _k: self._apply_desktop_prefs())
        self.theme_seg.selectionChanged.connect(lambda _k: self._apply_desktop_prefs())
        self.search_mode_seg.selectionChanged.connect(lambda _k: self._apply_desktop_prefs())
        self.palette_search_mode_seg.selectionChanged.connect(lambda _k: self._apply_desktop_prefs())
        self.font_size_combo.currentIndexChanged.connect(lambda _i: self._apply_desktop_prefs())
        self.language_combo.currentIndexChanged.connect(lambda _i: self._apply_desktop_prefs())
        for p_chk in (
            self.auto_start_chk,
            self.reduce_motion_chk,
            self.smooth_scroll_chk,
            self.native_titlebar_chk,
            self.palette_settings_chk,
            self.palette_moderation_chk,
            self.dev_mode_chk,
            self.close_tray_chk,
            self.check_upd_chk,
            self.prerelease_chk,
        ):
            p_chk.toggled.connect(lambda _v: self._apply_desktop_prefs())

        # Conditional visibility with smooth expand/collapse animations
        self.mode_seg.selectionChanged.connect(lambda _k: self._sync_dynamic_rows(animate=True))
        self.rehearsal_chk.toggled.connect(lambda _v: self._sync_dynamic_rows(animate=True))
        self.admin_mode_seg.selectionChanged.connect(self._on_admin_mode_changed)
        self.room_mode_seg.selectionChanged.connect(lambda _k: self._sync_dynamic_rows(animate=True))
        self.use_trust_store_chk.toggled.connect(lambda _v: self._sync_dynamic_rows(animate=True))
        self.random_port_chk.toggled.connect(lambda _v: self._sync_dynamic_rows(animate=True))
        self.enable_mdns_chk.toggled.connect(lambda _v: self._sync_dynamic_rows(animate=True))
        self.tls_chk.toggled.connect(lambda _v: self._sync_dynamic_rows(animate=True))
        self.check_upd_chk.toggled.connect(lambda _v: self._sync_dynamic_rows(animate=True))
        self.audio_stream_chk.toggled.connect(self._on_audio_stream_toggled)

        # Live server controls apply immediately (segmented / combos / switches) or debounced (text / spin)
        for seg in (
            self.mode_seg,
            self.jump_mode_seg,
            self.room_mode_seg,
        ):
            seg.selectionChanged.connect(lambda _k: self._schedule_auto_apply(immediate=True))
        self.auto_title_combo.currentIndexChanged.connect(self._on_auto_title_changed)
        for combo in (
            self.monitor_combo,
            self.backend_combo,
            self.join_policy_combo,
            self.log_level_combo,
        ):
            combo.currentIndexChanged.connect(lambda _i: self._schedule_auto_apply(immediate=True))
        for chk in (
            self.enable_preview_chk,
            self.enable_overlay_chk,
            self.rehearsal_chk,
            self.freeze_qa_chk,
            self.qa_chk,
            self.use_trust_store_chk,
            self.random_port_chk,
            self.enable_mdns_chk,
            self.no_firewall_chk,
            self.tls_chk,
            self.purge_exit_chk,
            self.ephemeral_chk,
            self.auto_daemon_chk,
            self.trace_events_chk,
        ):
            chk.toggled.connect(lambda _v: self._schedule_auto_apply(immediate=True))
        for spin in (
            self.slide_spin,
            self.port_spin,
            self.transfer_timeout_spin,
            self.slide_warn_spin,
            self.wrap_up_spin,
        ):
            spin.valueChanged.connect(lambda _v: self._schedule_auto_apply(immediate=False))
        self.target_min_spin.valueChanged.connect(lambda _v: self._schedule_auto_apply(immediate=False))
        for edit in (
            self.title_edit,
            self.deck_edit,
            self.admin_pass_edit,
            self.transfer_pass_edit,
            self.token_edit,
            self.trust_store_edit,
            self.trusted_proxies_edit,
            self.host_edit,
            self.mdns_name_edit,
        ):
            edit.editingFinished.connect(lambda: self._schedule_auto_apply(immediate=False))
        self.join_pin_edit.editingFinished.connect(self._on_join_pin_finished)
        for picker in (
            self._deck_picker,
            self._trust_store_picker,
            self._tls_cert_picker,
            self._tls_key_picker,
            self._log_file_picker,
        ):
            picker.pathChanged.connect(lambda _p: self._schedule_auto_apply(immediate=True))

    def _on_auto_title_changed(self, _index: int) -> None:
        self._sync_dynamic_rows(animate=True)
        self._schedule_auto_apply(immediate=True)

    def _on_admin_mode_changed(self, key: str) -> None:
        self._sync_dynamic_rows(animate=True)
        if self._loading:
            return
        if key == "password":
            opts = self._options_for_validation()
            if not opts.get("admin_password"):
                # Reveal and focus the password field without firing a premature error toast
                self._admin_pass_hint.setVisible(True)
                QtCore.QTimer.singleShot(185, self, self.admin_pass_edit.setFocus)
                return
        self._admin_pass_hint.setVisible(False)
        self._schedule_auto_apply(immediate=True)

    def _schedule_auto_apply(self, *, immediate: bool) -> None:
        if self._loading:
            return
        if immediate:
            self._auto_apply_timer.stop()
            self._apply_live(silent_ok=True)
            return
        self._auto_apply_timer.start(320)

    def _apply_live_auto(self) -> None:
        if self._loading:
            return
        self._apply_live(silent_ok=True)

    def _on_audio_stream_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        try:
            self._get_backend().set_feature_flag("audio_stream", bool(checked))
            self._notify(
                "Host audio streaming enabled." if checked else "Host audio streaming disabled.",
                "ok" if checked else "info",
            )
            self._on_mutated()
        except Exception as exc:
            self._notify(f"Audio stream toggle failed: {exc}", "err")
            prev = self._loading
            self._loading = True
            try:
                self.audio_stream_chk.setChecked(not checked)
            finally:
                self._loading = prev

    def _sync_dynamic_rows(self, *, animate: bool = True) -> None:
        anim = animate and not self._loading
        cur_mode = (self.mode_seg.current_key() or "presentation").lower()
        is_single = (self.room_mode_seg.current_key() or "single") == "single"
        is_custom_title = str(self.auto_title_combo.currentData() or "off").lower() == "custom"
        self._custom_title_row.set_revealed(is_custom_title, animate=anim)
        self._qa_row.set_revealed(cur_mode == "presentation" and not is_single, animate=anim)
        self._audio_stream_row.set_revealed(cur_mode in ("remote", "media"), animate=anim)
        self._prerelease_row.set_revealed(self.check_upd_chk.isChecked(), animate=anim)
        reh_on = self.rehearsal_chk.isChecked()
        self._target_min_row.set_revealed(reh_on, animate=anim)
        self._slide_warn_row.set_revealed(reh_on, animate=anim)
        self._wrap_up_row.set_revealed(reh_on, animate=anim)
        self._freeze_qa_row.set_revealed(reh_on, animate=anim)
        is_pw = (self.admin_mode_seg.current_key() or "first") == "password"
        self._admin_pass_row.set_revealed(is_pw, animate=anim)
        if not is_pw:
            self._admin_pass_hint.setVisible(False)
        self._transfer_pass_row.set_revealed(not is_pw, animate=anim)
        self._transfer_timeout_row.set_revealed(not is_pw, animate=anim)
        self._join_policy_row.set_revealed(not is_single, animate=anim)
        self._trust_store_row.set_revealed(self.use_trust_store_chk.isChecked(), animate=anim)
        self._port_row.set_revealed(not self.random_port_chk.isChecked(), animate=anim)
        self._mdns_name_row.set_revealed(False, animate=False)
        tls_on = self.tls_chk.isChecked()
        self._tls_cert_row.set_revealed(tls_on, animate=anim)
        self._tls_key_row.set_revealed(tls_on, animate=anim)
        if not tls_on:
            self._tls_pem_hint.setVisible(False)

    def sync_preferences_from_app(self) -> None:
        if self._get_prefs is None:
            return
        prev = self._loading
        self._loading = True
        try:
            prefs = self._get_prefs()
            self.ui_profile_seg.set_current(prefs.ui_profile, emit=False)
            self.theme_seg.set_current(prefs.theme, emit=False)
            self.search_mode_seg.set_current(prefs.default_search_mode, emit=False)
            self.palette_search_mode_seg.set_current(prefs.palette_search_mode, emit=False)
            f_idx = self.font_size_combo.findData(prefs.ui_font_size)
            if f_idx >= 0:
                self.font_size_combo.setCurrentIndex(f_idx)
            l_idx = self.language_combo.findData(prefs.language)
            if l_idx >= 0:
                self.language_combo.setCurrentIndex(l_idx)
            self.auto_start_chk.setChecked(prefs.auto_start_server)
            self.reduce_motion_chk.setChecked(prefs.reduce_motion)
            self.smooth_scroll_chk.setChecked(prefs.smooth_scrolling)
            self.native_titlebar_chk.setChecked(prefs.use_native_titlebar)
            self.palette_settings_chk.setChecked(prefs.palette_include_settings)
            self.palette_moderation_chk.setChecked(prefs.palette_include_moderation)
            self.dev_mode_chk.setChecked(prefs.dev_mode)
            self.close_tray_chk.setChecked(prefs.close_to_tray)
            self.check_upd_chk.setChecked(prefs.check_updates_opt_in)
            self.prerelease_chk.setChecked(prefs.include_prerelease)
        finally:
            self._loading = prev
        self._sync_dynamic_rows(animate=False)

    def _apply_desktop_prefs(self) -> None:
        if self._loading or self._on_apply_prefs is None:
            return
        theme = self.theme_seg.current_key() or "system"
        ui_profile = self.ui_profile_seg.current_key() or "simple"
        font_sz = int(self.font_size_combo.currentData() or DEFAULT_UI_FONT_SIZE)
        search_mode = self.search_mode_seg.current_key() or "regular"
        palette_search_mode = self.palette_search_mode_seg.current_key() or "fuzzy"
        lang = str(self.language_combo.currentData() or "en")
        cur_prefs = self._get_prefs() if self._get_prefs is not None else GuiPreferences()
        interval = cur_prefs.telemetry_interval_ms
        prefs = GuiPreferences(
            theme=theme,
            ui_font_size=font_sz,
            reduce_motion=self.reduce_motion_chk.isChecked(),
            smooth_scrolling=self.smooth_scroll_chk.isChecked(),
            dev_mode=self.dev_mode_chk.isChecked(),
            close_to_tray=self.close_tray_chk.isChecked(),
            tray_hint_shown=cur_prefs.tray_hint_shown,
            check_updates_opt_in=self.check_upd_chk.isChecked(),
            include_prerelease=self.prerelease_chk.isChecked(),
            telemetry_interval_ms=interval,
            auto_apply_settings=True,
            auto_start_server=self.auto_start_chk.isChecked(),
            default_search_mode=search_mode,
            language=lang,
            ui_profile=ui_profile,
            use_native_titlebar=self.native_titlebar_chk.isChecked(),
            palette_include_settings=self.palette_settings_chk.isChecked(),
            palette_include_moderation=self.palette_moderation_chk.isChecked(),
            palette_search_mode=palette_search_mode,
            palette_recents=list(cur_prefs.palette_recents),
        ).normalized()
        self._on_apply_prefs(prefs)

    def load_from_backend(self) -> None:
        """Populate form fields from active runtime configuration."""
        prev = self._loading
        self._loading = True
        try:
            backend = self._get_backend()
            snap = backend.snapshot()
            self.mode_seg.set_current(str(snap.get("mode") or "presentation"), emit=False)
            rem_audio = snap.get("remote_audio")
            if isinstance(rem_audio, dict):
                self.audio_stream_chk.setChecked(bool(rem_audio.get("enabled", False)))
                self.audio_stream_chk.setEnabled(bool(rem_audio.get("available", True)))
            at_idx = self.auto_title_combo.findData(str(snap.get("auto_title_mode") or "auto"))
            if at_idx >= 0:
                self.auto_title_combo.setCurrentIndex(at_idx)
            self.room_mode_seg.set_current(
                "single" if bool(snap.get("lock_ip", True)) else "multi", emit=False
            )
            pol_idx = self.join_policy_combo.findData(str(snap.get("join_policy") or "allow"))
            if pol_idx >= 0:
                self.join_policy_combo.setCurrentIndex(pol_idx)
            snapshot_monitors = snap.get("monitors") or []
            desired: list[tuple[str, str]] = []
            seen_mids: set[str] = set()
            for m in snapshot_monitors:
                if isinstance(m, dict) and m.get("id"):
                    mid = str(m["id"])
                    if mid not in seen_mids:
                        seen_mids.add(mid)
                        desired.append((mid, str(m.get("label") or mid)))
            if not desired:
                desired = [("auto", "Auto (Active / Primary)"), ("primary", "Primary Monitor")]
            cur_ids = [
                str(self.monitor_combo.itemData(i) or "") for i in range(self.monitor_combo.count())
            ]
            if cur_ids != [d[0] for d in desired]:
                self.monitor_combo.clear()
                for mid, mlbl in desired:
                    self.monitor_combo.addItem(mlbl, mid)
            sel_mon = str(snap.get("selected_monitor") or "auto")
            if isinstance(backend, InProcessBackend):
                cfg = backend.state.config
                sel_mon = cfg.target_monitor or sel_mon
                self.title_edit.setText(cfg.title or "")
                at_cfg_idx = self.auto_title_combo.findData(cfg.auto_title_mode or "auto")
                if at_cfg_idx >= 0:
                    self.auto_title_combo.setCurrentIndex(at_cfg_idx)
                self.deck_edit.setText(cfg.deck_path or "")
                self.slide_spin.setValue(int(cfg.initial_slide))
                self.jump_mode_seg.set_current(cfg.jump_mode, emit=False)
                self.enable_preview_chk.setChecked(cfg.enable_preview)
                self.enable_overlay_chk.setChecked(cfg.enable_overlay)
                self.rehearsal_chk.setChecked(cfg.rehearsal_mode)
                reh_snap = backend.state.rehearsal.snapshot()
                self.target_min_spin.setValue(
                    float(reh_snap.get("target_minutes") or cfg.target_minutes or 0.0)
                )
                self.slide_warn_spin.setValue(int(reh_snap.get("slide_warn_seconds") or 0))
                self.wrap_up_spin.setValue(int(reh_snap.get("wrap_up_seconds") or 60))
                self.freeze_qa_chk.setChecked(bool(reh_snap.get("freeze_during_qa")))
                self.qa_chk.setChecked(cfg.qa_enabled)
                self.admin_mode_seg.set_current(cfg.admin_mode, emit=False)
                self.join_pin_edit.setText(cfg.join_pin or "")
                self.transfer_timeout_spin.setValue(int(cfg.transfer_timeout))
                self.room_mode_seg.set_current("single" if cfg.lock_ip else "multi", emit=False)
                self.use_trust_store_chk.setChecked(bool(cfg.use_trust_store))
                self.trust_store_edit.setText(cfg.trust_store_path or "")
                self.trusted_proxies_edit.setText(", ".join(cfg.trusted_proxies))
                self.host_edit.setText(cfg.host)
                self.port_spin.setValue(int(cfg.port))
                self.random_port_chk.setChecked(bool(cfg.random_port))
                self.enable_mdns_chk.setChecked(bool(cfg.enable_mdns))
                self.mdns_name_edit.setText(cfg.mdns_name)
                self.tls_chk.setChecked(bool(cfg.tls))
                self.tls_cert_edit.setText(cfg.tls_cert or "")
                self.tls_key_edit.setText(cfg.tls_key or "")
                self.purge_exit_chk.setChecked(bool(cfg.purge_on_exit))
                self.ephemeral_chk.setChecked(bool(cfg.ephemeral))
                self.backend_combo.setCurrentText(cfg.backend)
                self.auto_daemon_chk.setChecked(bool(cfg.auto_start_daemon))
            else:
                sec_raw = snap.get("security")
                sec_map: dict[str, Any] = sec_raw if isinstance(sec_raw, dict) else {}
                pin_raw = sec_map.get("pin")
                pin_map: dict[str, Any] = pin_raw if isinstance(pin_raw, dict) else {}
                if pin_map.get("pin"):
                    self.join_pin_edit.setText(str(pin_map.get("pin") or ""))
            m_idx = self.monitor_combo.findData(sel_mon)
            if m_idx >= 0:
                self.monitor_combo.setCurrentIndex(m_idx)
            self.sync_preferences_from_app()
        finally:
            self._loading = prev
        self._last_loaded_opts = dict(self.collect_options())
        self._sync_pin_controls(animate=False)
        self._sync_dynamic_rows(animate=False)

    def collect_options(self) -> dict[str, Any]:
        proxies = [p.strip() for p in self.trusted_proxies_edit.text().split(",") if p.strip()]
        target_min = self.target_min_spin.value()
        return {
            "config_path": self.config_file_edit.text().strip() or None,
            "mode": self.mode_seg.current_key() or "presentation",
            "title": (
                self.title_edit.text().strip() or None
                if str(self.auto_title_combo.currentData() or "auto").lower() == "custom"
                else None
            ),
            "auto_title_mode": str(self.auto_title_combo.currentData() or "auto"),
            "deck_path": self.deck_edit.text().strip() or None,
            "slide": self.slide_spin.value(),
            "monitor": str(
                self.monitor_combo.currentData() or self.monitor_combo.currentText() or "auto"
            ).strip()
            or "auto",
            "jump_mode": self.jump_mode_seg.current_key() or "digits_enter",
            "no_preview": not self.enable_preview_chk.isChecked(),
            "no_overlay": not self.enable_overlay_chk.isChecked(),
            "rehearsal": self.rehearsal_chk.isChecked(),
            "target_minutes": target_min if target_min >= 0.5 else None,
            "slide_warn_seconds": (
                float(self.slide_warn_spin.value()) if self.slide_warn_spin.value() >= 10 else None
            ),
            "wrap_up_seconds": float(self.wrap_up_spin.value()),
            "freeze_during_qa": self.freeze_qa_chk.isChecked(),
            "qa": self.qa_chk.isChecked(),
            "join_policy": str(self.join_policy_combo.currentData() or "allow"),
            "admin_mode": self.admin_mode_seg.current_key() or "first",
            "admin_password": self.admin_pass_edit.text().strip() or None,
            "join_pin": self.join_pin_edit.text().strip() or None,
            "transfer_password": self.transfer_pass_edit.text().strip() or None,
            "transfer_timeout": self.transfer_timeout_spin.value(),
            "token": self.token_edit.text().strip() or None,
            "no_ip_lock": (self.room_mode_seg.current_key() or "single") != "single",
            "no_trust_store": not self.use_trust_store_chk.isChecked(),
            "trust_store_path": self.trust_store_edit.text().strip() or None,
            "trusted_proxies": proxies or None,
            "host": self.host_edit.text().strip() or DEFAULT_HOST,
            "port": self.port_spin.value(),
            "random_port": self.random_port_chk.isChecked(),
            "no_mdns": not self.enable_mdns_chk.isChecked(),
            "mdns_name": self.mdns_name_edit.text().strip() or "slider",
            "tls": self.tls_chk.isChecked(),
            "tls_cert": self.tls_cert_edit.text().strip() or None,
            "tls_key": self.tls_key_edit.text().strip() or None,
            "purge_on_exit": self.purge_exit_chk.isChecked(),
            "zero_trace": self.ephemeral_chk.isChecked(),
            "backend": self.backend_combo.currentText(),
            "no_auto_daemon": not self.auto_daemon_chk.isChecked(),
            "log_level": str(self.log_level_combo.currentData() or "info"),
            "log_file": self.log_file_edit.text().strip() or None,
            "trace_events": self.trace_events_chk.isChecked(),
            "no_firewall_check": self.no_firewall_chk.isChecked(),
        }

    def _options_for_validation(self) -> dict[str, Any]:
        opts = self.collect_options()
        backend = self._get_backend()
        if (
            opts.get("admin_mode") == "password"
            and not opts.get("admin_password")
            and isinstance(backend, InProcessBackend)
            and backend.state.config.admin_password
        ):
            opts["admin_password"] = backend.state.config.admin_password
        return opts

    def _apply_live(self, *, silent_ok: bool = False) -> None:
        opts = self._options_for_validation()
        # Defer premature validation while user is mid-entry on conditional fields
        if opts.get("admin_mode") == "password" and not opts.get("admin_password"):
            self._admin_pass_hint.setVisible(True)
            return
        self._admin_pass_hint.setVisible(False)
        if bool(opts.get("tls_cert")) != bool(opts.get("tls_key")):
            self._tls_pem_hint.setVisible(True)
            return
        self._tls_pem_hint.setVisible(False)
        try:
            build_config_from_gui_options(opts)
        except (ConfigError, ValueError) as exc:
            self._notify(f"Validation Error: {exc}", "err")
            return
        backend = self._get_backend()
        diff_opts = {
            k: v
            for k, v in opts.items()
            if k not in self._last_loaded_opts or self._last_loaded_opts.get(k) != v
        }
        if not diff_opts:
            return
        applied_opts = dict(opts)

        def _finish(res: Any) -> None:
            self._last_loaded_opts = applied_opts
            self._on_mutated()
            rebound = bool(res.get("rebound")) if isinstance(res, dict) else False
            restart_req = bool(res.get("restart_required")) if isinstance(res, dict) else False
            if restart_req:
                reason = str(
                    res.get("restart_reason")
                    or "TLS change saved. Stop and Start Server to apply encryption changes."
                )
                self._notify(f"TLS Restart Required: {reason}", "warn")
            elif not silent_ok or rebound:
                self._notify(
                    "Listener Rebound: Applied live changes and rebound server listener seamlessly."
                    if rebound
                    else "Settings Saved: Changes applied live.",
                    "ok",
                )

        runner = getattr(self.window(), "_runner", None) if self.isVisible() else None
        if runner is not None and hasattr(runner, "submit"):
            runner.submit(
                lambda: backend.apply_live_config(diff_opts),
                on_done=_finish,
                on_error=lambda e: self._notify(f"Apply Error: {e}", "err"),
            )
            return
        try:
            res = backend.apply_live_config(diff_opts)
        except Exception as exc:
            self._notify(f"Apply Error: {exc}", "err")
            return
        _finish(res)

    def _browse_deck(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Select Slide Deck", "", "Decks (*.pptx *.odp *.pdf);;All Files (*)"
        )
        if path:
            self._deck_picker.set_path(path, emit=True)

    def _browse_tls_cert(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Load TLS Certificate PEM", "", "Certificates (*.pem *.crt *.cer);;All Files (*)"
        )
        if path:
            self._tls_cert_picker.set_path(path, emit=True)

    def _browse_tls_key(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Load TLS Private Key PEM", "", "Private Keys (*.pem *.key);;All Files (*)"
        )
        if path:
            self._tls_key_picker.set_path(path, emit=True)

    def _browse_trust_store(self) -> None:
        default_dest = self.trust_store_edit.text().strip() or "trusted_devices.json"
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Choose Trust Store File",
            default_dest,
            "JSON Files (*.json);;All Files (*)",
        )
        if path:
            self._trust_store_picker.set_path(path, emit=True)

    def _browse_log_file(self) -> None:
        default_dest = self.log_file_edit.text().strip() or "slider.log"
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Choose Structured Log File",
            default_dest,
            "Log Files (*.log *.txt);;All Files (*)",
        )
        if path:
            self._log_file_picker.set_path(path, emit=True)

    def _load_deck_live(self) -> None:
        path = self.deck_edit.text().strip()
        if not path:
            self._notify("Select a .pptx, .odp, or .pdf deck first.", "warn")
            return
        backend = self._get_backend()
        if not isinstance(backend, InProcessBackend):
            self._notify("Live deck loading is available when running in-process.", "warn")
            return
        try:
            res = backend.load_deck_file(path)
        except Exception as exc:
            self._notify(f"Deck load failed: {exc}", "err")
            return
        self._on_mutated()
        self._notify(f"Loaded {res['name']} ({res['slides']} slides).", "ok")

    def _browse_config_file(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Load Config File", "", "Config (*.toml *.json);;All Files (*)"
        )
        if path:
            self._config_file_picker.set_path(path, emit=True)
            self._auto_lint_loaded_config(Path(path))

    def _auto_lint_loaded_config(self, target: Path) -> None:
        report = lint_config_file(target.expanduser())
        lines = [d.format_line() for d in report.diagnostics]
        self.config_output.setPlainText("\n".join(lines) if lines else "OK")
        t = self._tokens
        if report.ok and not lines:
            self.config_banner.setVisible(False)
            self._apply_loaded_config_file(target.expanduser())
            self._notify(f"Loaded & validated {target.name}.", "ok")
        else:
            bg, bd, fg = (
                (t.warn_bg, t.warn_border, t.warn_text)
                if report.ok
                else (t.err_bg, t.err_border, t.err_text)
            )
            self.config_banner.setStyleSheet(
                f"QFrame#SubCard {{ background: {bg}; border: 1px solid {bd}; border-radius: 10px; }}"
            )
            self.config_banner_lbl.setStyleSheet(f"color: {fg}; font-weight: 600;")
            self.config_banner_lbl.setText("\n".join(lines[:6]))
            self.config_banner.setVisible(True)
            if report.ok:
                self._apply_loaded_config_file(target.expanduser())
            self._notify(
                f"Config {target.name} loaded with warnings — see banner."
                if report.ok
                else f"Config {target.name} has errors — see banner.",
                "warn" if report.ok else "err",
            )

    def _apply_loaded_config_file(self, target: Path) -> None:
        """Apply validated fields from a loaded .json/.toml config file live."""
        from ..config import build_config

        try:
            loaded = build_config(config_path=target)
        except (ConfigError, OSError, ValueError) as exc:
            self.config_banner.setStyleSheet(
                f"QFrame#SubCard {{ background: {self._tokens.err_bg}; "
                f"border: 1px solid {self._tokens.err_border}; border-radius: 10px; }}"
            )
            self.config_banner_lbl.setStyleSheet(f"color: {self._tokens.err_text}; font-weight: 600;")
            self.config_banner_lbl.setText(str(exc))
            self.config_banner.setVisible(True)
            return
        prev = self._loading
        self._loading = True
        try:
            self.mode_seg.set_current(loaded.mode, emit=False)
            self.title_edit.setText(loaded.title or "")
            at_idx = self.auto_title_combo.findData(loaded.auto_title_mode or "auto")
            if at_idx >= 0:
                self.auto_title_combo.setCurrentIndex(at_idx)
            self.host_edit.setText(loaded.host)
            self.port_spin.setValue(int(loaded.port))
            self.random_port_chk.setChecked(bool(loaded.random_port))
            self.room_mode_seg.set_current("single" if loaded.lock_ip else "multi", emit=False)
            pol_idx = self.join_policy_combo.findData(loaded.join_policy)
            if pol_idx >= 0:
                self.join_policy_combo.setCurrentIndex(pol_idx)
            self.admin_mode_seg.set_current(loaded.admin_mode, emit=False)
            self.jump_mode_seg.set_current(loaded.jump_mode, emit=False)
            self.enable_preview_chk.setChecked(bool(loaded.enable_preview))
            self.enable_overlay_chk.setChecked(bool(loaded.enable_overlay))
            self.enable_mdns_chk.setChecked(bool(loaded.enable_mdns))
            self.mdns_name_edit.setText(loaded.mdns_name)
            self.tls_chk.setChecked(bool(loaded.tls))
            self.qa_chk.setChecked(bool(loaded.qa_enabled))
            self.rehearsal_chk.setChecked(bool(loaded.rehearsal_mode))
            if loaded.target_minutes is not None:
                self.target_min_spin.setValue(float(loaded.target_minutes))
            self.purge_exit_chk.setChecked(bool(loaded.purge_on_exit))
            self.backend_combo.setCurrentText(loaded.backend)
            self.auto_daemon_chk.setChecked(bool(loaded.auto_start_daemon))
        finally:
            self._loading = prev
        self._sync_dynamic_rows(animate=False)
        self._schedule_auto_apply(immediate=True)

    def _save_config_file(self) -> None:
        import json as _json

        dest, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Config File", "slider-config.json", "JSON Config (*.json);;All Files (*)"
        )
        if not dest:
            return
        opts = self.collect_options()
        export_data = {
            "schema_version": 2,
            "mode": opts["mode"],
            "title": opts["title"],
            "auto_title_mode": opts["auto_title_mode"],
            "host": opts["host"],
            "port": opts["port"],
            "random_port": opts["random_port"],
            "lock_ip": not opts["no_ip_lock"],
            "join_policy": opts["join_policy"],
            "admin_mode": opts["admin_mode"],
            "target_monitor": opts["monitor"],
            "jump_mode": opts["jump_mode"],
            "enable_preview": not opts["no_preview"],
            "enable_overlay": not opts["no_overlay"],
            "enable_mdns": not opts["no_mdns"],
            "mdns_name": opts["mdns_name"],
            "tls": opts["tls"],
            "qa_enabled": opts["qa"],
            "rehearsal_mode": opts["rehearsal"],
            "target_minutes": opts["target_minutes"],
            "purge_on_exit": opts["purge_on_exit"],
            "backend": opts["backend"],
            "auto_start_daemon": not opts["no_auto_daemon"],
        }
        try:
            target = Path(dest)
            target.write_text(_json.dumps(export_data, indent=2) + "\n", encoding="utf-8")
            self._config_file_picker.set_path(str(target), emit=False)
            self.config_banner.setVisible(False)
            self._notify(f"Saved configuration to {target.name}.", "ok")
        except OSError as exc:
            self._notify(f"Could not save config: {exc}", "err")
