"""Polished custom dialogs (ConfirmDialog, AboutDialog, HelpDialog) with clean hierarchy & motion."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import secrets
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from .. import format_version
from . import detect_qt_capability
from .animations import MotionConfig, animate_dialog_entrance
from .icons import build_qt_tray_icon, enable_styled_clear_button, get_icon, qt_text
from .theme import ThemeTokens


class TlsCertDialog(QtWidgets.QDialog):
    """Certificate inspector dialog opened from the clickable TLS Lock badge."""

    def __init__(
        self,
        cert_info: dict[str, Any],
        tokens: ThemeTokens,
        motion: MotionConfig,
        *,
        ca_download_url: str = "",
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("TLS Certificate Details")
        self.setModal(True)
        self.setMinimumWidth(470)
        self._motion = motion

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        container = QtWidgets.QWidget(self)
        outer.addWidget(container)

        lay = QtWidgets.QVBoxLayout(container)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)

        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(10)
        ic = QtWidgets.QLabel(container)
        ic.setPixmap(get_icon("lock", color=tokens.ok).pixmap(26, 26))
        hdr.addWidget(ic)
        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(2)
        title = QtWidgets.QLabel("LAN HTTPS / WSS Certificate", container)
        title.setObjectName("CardTitle")
        is_ca = bool(cert_info.get("is_local_ca"))
        sub_txt = (
            "Signed by Slider Local LAN CA (persistent across restarts)."
            if is_ca
            else "Self-signed or custom PEM TLS certificate."
        )
        sub = QtWidgets.QLabel(sub_txt, container)
        sub.setObjectName("MutedLabel")
        title_col.addWidget(title)
        title_col.addWidget(sub)
        hdr.addLayout(title_col, 1)
        lay.addLayout(hdr)

        form = QtWidgets.QFormLayout()
        form.setSpacing(8)
        sans = cert_info.get("sans") or []
        sans_txt = ", ".join(str(s) for s in sans) if isinstance(sans, list) and sans else "—"
        key_txt = (
            f"{cert_info.get('key_algorithm') or 'RSA'} {cert_info.get('key_size') or ''} bit".strip()
        )
        not_after = str(cert_info.get("not_after") or "—")
        expiry_note = not_after
        if not_after and not_after != "—":
            try:
                dt = datetime.fromisoformat(not_after.replace("Z", "+00:00"))
                days_left = max(0, (dt - datetime.now(UTC)).days)
                expiry_note = f"{not_after}  ({days_left}d remaining)"
            except ValueError:
                pass

        for label, val in (
            ("Subject:", str(cert_info.get("subject") or "—")),
            ("Issuer:", str(cert_info.get("issuer") or "—")),
            ("SANs:", sans_txt),
            ("Key:", key_txt),
            ("Valid From:", str(cert_info.get("not_before") or "—")),
            ("Expires:", expiry_note),
            ("Serial:", str(cert_info.get("serial") or "—")),
        ):
            v_lbl = QtWidgets.QLabel(val, container)
            v_lbl.setWordWrap(True)
            v_lbl.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(label, v_lbl)

        sha = str(cert_info.get("sha256") or "—")
        sha_row = QtWidgets.QHBoxLayout()
        sha_lbl = QtWidgets.QLabel(sha, container)
        sha_lbl.setObjectName("MonoLabel")
        sha_lbl.setWordWrap(True)
        sha_lbl.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        copy_sha = QtWidgets.QPushButton("Copy", container)
        copy_sha.setObjectName("ChipBtn")
        copy_sha.clicked.connect(lambda _c=False: QtWidgets.QApplication.clipboard().setText(sha))
        sha_row.addWidget(sha_lbl, 1)
        sha_row.addWidget(copy_sha)
        form.addRow("SHA-256:", sha_row)
        lay.addLayout(form)

        if ca_download_url:
            tip = QtWidgets.QLabel(
                "Optional: to remove browser warnings on your own phone/tablet, download Slider's "
                f"Local CA at {ca_download_url} and install it explicitly. Slider never modifies "
                "your OS trust store automatically.",
                container,
            )
            tip.setObjectName("MutedLabel")
            tip.setWordWrap(True)
            tip.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            lay.addWidget(tip)

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch(1)
        close_btn = QtWidgets.QPushButton("Close", container)
        close_btn.setObjectName("PrimaryBtn")
        close_btn.clicked.connect(self.accept)
        btns.addWidget(close_btn)
        lay.addLayout(btns)
        center_on_parent(self, parent)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        animate_dialog_entrance(self, self._motion)


def center_on_parent(dialog: QtWidgets.QDialog, parent: QtWidgets.QWidget | None) -> None:
    """Center *dialog* smoothly over its parent window when visible."""
    if parent is None:
        return
    win = parent.window()
    if win is not None and win.isVisible():
        geo = win.frameGeometry()
        dialog.adjustSize()
        x = geo.x() + max(0, (geo.width() - dialog.width()) // 2)
        y = geo.y() + max(0, (geo.height() - dialog.height()) // 2)
        dialog.move(x, y)


class ConfirmDialog(QtWidgets.QDialog):
    """Consistent styled confirmation modal replacing jarring stock QMessageBox dialogs."""

    def __init__(
        self,
        parent: QtWidgets.QWidget | None,
        title: str,
        body: str,
        *,
        confirm_label: str = "Confirm",
        cancel_label: str = "Cancel",
        danger: bool = True,
        tokens: ThemeTokens | None = None,
        motion: MotionConfig | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(390)
        self.setMaximumWidth(480)
        self._motion = motion or MotionConfig()

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        container = QtWidgets.QWidget(self)
        outer.addWidget(container)

        root = QtWidgets.QVBoxLayout(container)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(14)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(12)
        icon_lbl = QtWidgets.QLabel(container)
        icon_name = "warn" if danger else "info"
        icon_col = (
            (tokens.err if danger else tokens.accent)
            if tokens is not None
            else ("#ef4444" if danger else "#2563eb")
        )
        icon_lbl.setPixmap(get_icon(icon_name, color=icon_col).pixmap(26, 26))
        icon_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        top.addWidget(icon_lbl)

        text_col = QtWidgets.QVBoxLayout()
        text_col.setSpacing(6)
        title_lbl = QtWidgets.QLabel(title, container)
        title_lbl.setObjectName("CardTitle")
        title_lbl.setWordWrap(True)
        body_lbl = QtWidgets.QLabel(body, container)
        body_lbl.setObjectName("MutedLabel")
        body_lbl.setWordWrap(True)
        text_col.addWidget(title_lbl)
        text_col.addWidget(body_lbl)
        top.addLayout(text_col, 1)
        root.addLayout(top)

        btns = QtWidgets.QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)

        cancel_btn = QtWidgets.QPushButton(qt_text(cancel_label), container)
        cancel_btn.setAutoDefault(False)
        cancel_btn.setDefault(False)
        cancel_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        cancel_btn.clicked.connect(self.reject)

        confirm_btn = QtWidgets.QPushButton(qt_text(confirm_label), container)
        confirm_btn.setObjectName("DangerBtn" if danger else "PrimaryBtn")
        confirm_btn.setAutoDefault(True)
        confirm_btn.setDefault(True)
        confirm_btn.clicked.connect(self.accept)

        btns.addWidget(cancel_btn)
        btns.addWidget(confirm_btn)
        root.addLayout(btns)
        center_on_parent(self, parent)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        animate_dialog_entrance(self, self._motion)


class AboutDialog(QtWidgets.QDialog):
    """About Slider modal showing Slider's tray icon, version, commit, license, and GUI stack."""

    def __init__(
        self,
        tokens: ThemeTokens,
        motion: MotionConfig,
        *,
        on_check_updates: Callable[[], None] | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("About Slider")
        self.setModal(True)
        self.setMinimumWidth(440)
        self._motion = motion

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        container = QtWidgets.QWidget(self)
        outer.addWidget(container)

        lay = QtWidgets.QVBoxLayout(container)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)

        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(14)
        self.icon_lbl = QtWidgets.QLabel(container)
        self.icon_lbl.setPixmap(build_qt_tray_icon(64, status="none").pixmap(48, 48))
        self.icon_lbl.setFixedSize(48, 48)
        hdr.addWidget(self.icon_lbl)
        col = QtWidgets.QVBoxLayout()
        col.setSpacing(2)
        t = QtWidgets.QLabel(f"Slider {format_version()}", container)
        t.setObjectName("PageTitle")
        sub = QtWidgets.QLabel(
            "Cross-platform Wi-Fi presentation remote, desktop touchpad, and host controller.",
            container,
        )
        sub.setObjectName("MutedLabel")
        sub.setWordWrap(True)
        col.addWidget(t)
        col.addWidget(sub)
        hdr.addLayout(col, 1)
        lay.addLayout(hdr)

        cap = detect_qt_capability()
        stack_frame = QtWidgets.QFrame(container)
        stack_frame.setObjectName("SubCard")
        form = QtWidgets.QFormLayout(stack_frame)
        form.setContentsMargins(14, 12, 14, 12)
        form.setSpacing(6)
        form.addRow("Qt / PySide6:", QtWidgets.QLabel(cap.qt_version or "available"))
        form.addRow(
            "Telemetry Charts:",
            QtWidgets.QLabel("Native QPainter 60fps Smooth Splines"),
        )
        form.addRow(
            "Vector Icons:",
            QtWidgets.QLabel("qtawesome (Phosphor)" if cap.has_qtawesome else "Built-in SVG"),
        )
        form.addRow(
            "HTTP / Updates:",
            QtWidgets.QLabel("httpx + packaging" if cap.has_httpx else "stdlib urllib"),
        )
        form.addRow("License:", QtWidgets.QLabel("GPL-3.0-or-later"))
        lay.addWidget(stack_frame)

        btns = QtWidgets.QHBoxLayout()
        if on_check_updates is not None:
            upd = QtWidgets.QPushButton(qt_text("Check for Updates"), container)
            upd.setIcon(get_icon("update", color=tokens.accent_text))
            upd.setAutoDefault(False)

            def _open_updates() -> None:
                self.accept()
                on_check_updates()

            upd.clicked.connect(_open_updates)
            btns.addWidget(upd)
        btns.addStretch(1)
        close_btn = QtWidgets.QPushButton("Close", container)
        close_btn.setObjectName("PrimaryBtn")
        close_btn.clicked.connect(self.accept)
        btns.addWidget(close_btn)
        lay.addLayout(btns)
        center_on_parent(self, parent)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        animate_dialog_entrance(self, self._motion)


class HelpDialog(QtWidgets.QDialog):
    """Keyboard shortcuts, host workflow guide, and LAN/TLS quick reference."""

    def __init__(
        self,
        tokens: ThemeTokens,
        motion: MotionConfig,
        *,
        on_open_github_docs: Callable[[], None] | None = None,
        on_open_local_docs: Callable[[], None] | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Slider Host Guide & Shortcuts")
        self.setModal(True)
        self.resize(520, 440)
        self._motion = motion

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        container = QtWidgets.QWidget(self)
        outer.addWidget(container)

        lay = QtWidgets.QVBoxLayout(container)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)

        t = QtWidgets.QLabel("Host Cockpit Guide & Shortcuts", container)
        t.setObjectName("PageTitle")
        lay.addWidget(t)

        guide = QtWidgets.QTextBrowser(container)
        guide.setMarkdown(
            "### Keyboard Shortcuts\n"
            "- **Ctrl+K** — Open Command Palette (jump to any page, mode, or security control)\n"
            "- **Ctrl+B** — Collapse / expand sidebar rail (great for Sway / Hyprland / i3 tiles)\n"
            "- **Ctrl+1 .. Ctrl+5** — Switch directly between Cockpit pages\n"
            "- **Ctrl++ / Ctrl+- / Ctrl+0** — Increase, decrease, or reset UI font size (15px default)\n"
            "- **Esc** — Close any modal dialog or Command Palette\n\n"
            "### Recommended Presentation Workflow\n"
            "1. Start Slider on your presentation computer — the **Home** screen opens ready.\n"
            "2. Scan the **Remote** or **Admin** QR code from your phone/tablet on the same Wi-Fi.\n"
            "3. Start your fullscreen slideshow; Slider stays quietly in the system tray.\n"
            "4. Use **Settings** to enable HTTPS / TLS, Join PIN, or zero-trace public-PC mode.\n\n"
            "### Troubleshooting Quick Tips\n"
            "- **Phone cannot connect?** Verify both devices share the same Wi-Fi (not Guest isolation) and check **Dev → Host Diagnostics**.\n"
            "- **Stuck drawing on screen?** Click **Panic Clear Overlay** from Home, Stage, or the System Tray.\n"
        )
        lay.addWidget(guide, 1)

        btns = QtWidgets.QHBoxLayout()
        btns.setSpacing(8)
        if on_open_local_docs is not None:
            local_btn = QtWidgets.QPushButton("Local HTML Docs", container)
            local_btn.setObjectName("ChipBtn")
            local_btn.setIcon(get_icon("open", color=tokens.text))
            local_btn.clicked.connect(on_open_local_docs)
            btns.addWidget(local_btn)
        if on_open_github_docs is not None:
            gh_btn = QtWidgets.QPushButton("GitHub Docs", container)
            gh_btn.setObjectName("ChipBtn")
            gh_btn.setIcon(get_icon("open", color=tokens.accent_text))
            gh_btn.clicked.connect(on_open_github_docs)
            btns.addWidget(gh_btn)
        btns.addStretch(1)
        close_btn = QtWidgets.QPushButton("Close", container)
        close_btn.setObjectName("PrimaryBtn")
        close_btn.clicked.connect(self.accept)
        btns.addWidget(close_btn)
        lay.addLayout(btns)
        center_on_parent(self, parent)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        animate_dialog_entrance(self, self._motion)


class JoinPinDialog(QtWidgets.QDialog):
    """Focused modal for setting a custom Join PIN, generating a random PIN, or disabling PIN."""

    def __init__(
        self,
        tokens: ThemeTokens,
        motion: MotionConfig,
        *,
        enabled: bool,
        current_pin: str = "",
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Join PIN Protection")
        self.setModal(True)
        self.setMinimumWidth(420)
        self.setMaximumWidth(500)
        self._motion = motion
        self._result_action: str = "cancel"  # "enable" | "disable" | "cancel"
        self._result_pin: str = ""

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        container = QtWidgets.QWidget(self)
        outer.addWidget(container)

        lay = QtWidgets.QVBoxLayout(container)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)

        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(10)
        icon_lbl = QtWidgets.QLabel(container)
        icon_lbl.setPixmap(get_icon("key", color=tokens.accent_text).pixmap(22, 22))
        title_lbl = QtWidgets.QLabel("Join PIN Protection", container)
        title_lbl.setObjectName("CardTitle")
        status_lbl = QtWidgets.QLabel(
            f"Active ({current_pin})"
            if (enabled and current_pin)
            else ("Active" if enabled else "Disabled"),
            container,
        )
        status_lbl.setObjectName("MutedLabel")
        hdr.addWidget(icon_lbl)
        hdr.addWidget(title_lbl, 1)
        hdr.addWidget(status_lbl)
        lay.addLayout(hdr)

        desc = QtWidgets.QLabel(
            "Require a 4-8 character PIN when new phones or tablets join. "
            "Existing admin sessions are never kicked when setting or updating the PIN.",
            container,
        )
        desc.setObjectName("MutedLabel")
        desc.setWordWrap(True)
        lay.addWidget(desc)

        input_row = QtWidgets.QHBoxLayout()
        input_row.setSpacing(8)
        self.pin_edit = QtWidgets.QLineEdit(current_pin, container)
        self.pin_edit.setPlaceholderText("Enter 4-8 char PIN or click Random")
        self.pin_edit.setMaxLength(8)
        enable_styled_clear_button(self.pin_edit, tokens)
        self.pin_edit.returnPressed.connect(self._on_enable)
        self.random_btn = QtWidgets.QPushButton("Random", container)
        self.random_btn.setObjectName("ChipBtn")
        self.random_btn.setIcon(get_icon("refresh", color=tokens.text))
        self.random_btn.clicked.connect(self._generate_random)
        input_row.addWidget(self.pin_edit, 1)
        input_row.addWidget(self.random_btn)
        lay.addLayout(input_row)

        self.error_lbl = QtWidgets.QLabel("", container)
        self.error_lbl.setStyleSheet(f"color: {tokens.err_text};")
        self.error_lbl.setVisible(False)
        lay.addWidget(self.error_lbl)

        btns = QtWidgets.QHBoxLayout()
        btns.setSpacing(8)
        self.disable_btn = QtWidgets.QPushButton("Disable PIN", container)
        self.disable_btn.setObjectName("DangerBtn")
        self.disable_btn.setVisible(bool(enabled))
        self.disable_btn.setAutoDefault(False)
        self.disable_btn.clicked.connect(self._on_disable)
        btns.addWidget(self.disable_btn)
        btns.addStretch(1)

        cancel_btn = QtWidgets.QPushButton("Cancel", container)
        cancel_btn.setAutoDefault(False)
        cancel_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        cancel_btn.clicked.connect(self.reject)

        self.enable_btn = QtWidgets.QPushButton("Update PIN" if enabled else "Enable PIN", container)
        self.enable_btn.setObjectName("PrimaryBtn")
        self.enable_btn.setDefault(True)
        self.enable_btn.clicked.connect(self._on_enable)

        btns.addWidget(cancel_btn)
        btns.addWidget(self.enable_btn)
        lay.addLayout(btns)
        center_on_parent(self, parent)

    @property
    def result_action(self) -> str:
        return self._result_action

    @property
    def result_pin(self) -> str:
        return self._result_pin

    def _generate_random(self) -> None:
        self.pin_edit.setText(f"{secrets.randbelow(900000) + 100000}")
        self.error_lbl.setVisible(False)

    def _on_enable(self) -> None:
        raw = self.pin_edit.text().strip()
        if raw and not (4 <= len(raw) <= 8):
            self.error_lbl.setText("PIN must be between 4 and 8 characters (or leave blank for auto).")
            self.error_lbl.setVisible(True)
            return
        self._result_action = "enable"
        self._result_pin = raw
        self.accept()

    def _on_disable(self) -> None:
        self._result_action = "disable"
        self._result_pin = ""
        self.accept()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        animate_dialog_entrance(self, self._motion)


class OneUseInviteDialog(QtWidgets.QDialog):
    """Modal dialog to mint a role-scoped, time-limited single-use QR invite."""

    _TTL_OPTIONS: tuple[tuple[str, int], ...] = (
        ("1 minute", 60),
        ("2 minutes", 120),
        ("5 minutes", 300),
        ("15 minutes", 900),
        ("1 hour", 3600),
    )

    _ROLE_OPTIONS: tuple[tuple[str, str], ...] = (
        ("Viewer / Q&A", "viewer"),
        ("Co-Presenter", "presenter"),
        ("Moderator (Q&A)", "moderator"),
    )

    def __init__(
        self,
        *,
        on_mint: Callable[[str, int], dict[str, Any]],
        tokens: ThemeTokens,
        motion: MotionConfig,
        task_runner: Any = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("1-Use Invite Link")
        self.setModal(True)
        self.setMinimumSize(460, 610)
        self.resize(480, 620)
        self._on_mint = on_mint
        self._tokens = tokens
        self._motion = motion
        self._runner = task_runner
        self._current_url = ""
        self._build_ui()
        center_on_parent(self, parent)
        self._mint_now()

    def _build_ui(self) -> None:
        from .icons import render_qr_matrix_to_pixmap
        from .widgets import ElidedLabel, StyledComboBox

        self._render_qr = render_qr_matrix_to_pixmap
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        title = QtWidgets.QLabel("Single-Use Invite Link", self)
        title.setObjectName("CardTitle")
        sub = QtWidgets.QLabel(
            "Works once and expires automatically. Ideal for handing a guest temporary access without sharing the main room URL.",
            self,
        )
        sub.setObjectName("MutedLabel")
        sub.setWordWrap(True)
        lay.addWidget(title)
        lay.addWidget(sub)

        form = QtWidgets.QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        form.addWidget(QtWidgets.QLabel("Role:", self), 0, 0)
        self.role_combo = StyledComboBox(self, min_width=150, max_width=220)
        for lbl, key in self._ROLE_OPTIONS:
            self.role_combo.addItem(qt_text(lbl), key)
        form.addWidget(self.role_combo, 0, 1)

        form.addWidget(QtWidgets.QLabel("Expires in:", self), 1, 0)
        self.ttl_combo = StyledComboBox(self, min_width=150, max_width=220)
        for lbl, secs in self._TTL_OPTIONS:
            self.ttl_combo.addItem(lbl, secs)
        self.ttl_combo.setCurrentIndex(1)  # 2 minutes default
        form.addWidget(self.ttl_combo, 1, 1)

        self.mint_btn = QtWidgets.QPushButton("Generate New", self)
        self.mint_btn.setObjectName("PrimaryBtn")
        self.mint_btn.setIcon(get_icon("refresh", color=self._tokens.text_on_accent))
        self.mint_btn.clicked.connect(self._mint_now)
        form.addWidget(self.mint_btn, 0, 2, 2, 1, QtCore.Qt.AlignmentFlag.AlignVCenter)
        form.setColumnStretch(1, 1)
        lay.addLayout(form)

        qr_frame = QtWidgets.QFrame(self)
        qr_frame.setObjectName("QrCard")
        qfl = QtWidgets.QVBoxLayout(qr_frame)
        qfl.setContentsMargins(14, 14, 14, 14)
        qfl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.qr_lbl = QtWidgets.QLabel("Generating…", qr_frame)
        self.qr_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.qr_lbl.setFixedSize(216, 216)
        self.qr_lbl.setStyleSheet("color: #0f172a; background: #ffffff;")
        qfl.addWidget(self.qr_lbl)
        qcenter = QtWidgets.QHBoxLayout()
        qcenter.addStretch(1)
        qcenter.addWidget(qr_frame)
        qcenter.addStretch(1)
        lay.addLayout(qcenter)

        self.meta_lbl = QtWidgets.QLabel("", self)
        self.meta_lbl.setObjectName("MutedLabel")
        self.meta_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.meta_lbl)

        url_box = QtWidgets.QFrame(self)
        url_box.setObjectName("SubCard")
        ul = QtWidgets.QHBoxLayout(url_box)
        ul.setContentsMargins(10, 8, 10, 8)
        ul.setSpacing(8)
        self.url_lbl = ElidedLabel("", parent=url_box)
        self.url_lbl.setObjectName("MonoLabel")
        self.copy_btn = QtWidgets.QPushButton("Copy", url_box)
        self.copy_btn.setObjectName("ChipBtn")
        self.copy_btn.setMinimumHeight(32)
        self.copy_btn.setIcon(get_icon("copy", color=self._tokens.text))
        self.copy_btn.clicked.connect(self._copy_url)
        ul.addWidget(self.url_lbl, 1)
        ul.addWidget(self.copy_btn)
        lay.addWidget(url_box)

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch(1)
        close_btn = QtWidgets.QPushButton("Close", self)
        close_btn.setObjectName("ChipBtn")
        close_btn.setMinimumHeight(32)
        close_btn.clicked.connect(self.accept)
        btns.addWidget(close_btn)
        lay.addLayout(btns)

    def showEvent(self, event: Any) -> None:
        self._closed = False
        super().showEvent(event)
        animate_dialog_entrance(self, self._motion)

    def closeEvent(self, event: Any) -> None:
        self._closed = True
        super().closeEvent(event)

    def _mint_now(self) -> None:
        role = str(self.role_combo.currentData() or "presenter")
        ttl_s = int(self.ttl_combo.currentData() or 120)
        self.mint_btn.setEnabled(False)

        def _apply(res: dict[str, Any]) -> None:
            if getattr(self, "_closed", False):
                return
            try:
                self.mint_btn.setEnabled(True)
                url = str(res.get("url") or "")
                self._current_url = url
                if url:
                    self.url_lbl.setText(url)
                    self.qr_lbl.setPixmap(self._render_qr(url, size_px=216))
                    ttl_lbl = self.ttl_combo.currentText()
                    role_lbl = self.role_combo.currentText()
                    self.meta_lbl.setText(f"1 use · {role_lbl} · expires in {ttl_lbl}")
                else:
                    self.meta_lbl.setText("Could not generate invite URL.")
            except RuntimeError:
                pass

        def _err(msg: str) -> None:
            if getattr(self, "_closed", False):
                return
            try:
                self.mint_btn.setEnabled(True)
                self.meta_lbl.setText(f"Error: {msg}")
            except RuntimeError:
                pass

        if self._runner is not None:
            self._runner.submit(lambda: self._on_mint(role, ttl_s), on_done=_apply, on_error=_err)
        else:
            try:
                _apply(self._on_mint(role, ttl_s))
            except Exception as exc:
                _err(str(exc))

    def _copy_url(self) -> None:
        if self._current_url:
            QtWidgets.QApplication.clipboard().setText(self._current_url)
            self.copy_btn.setText("Copied")
            QtCore.QTimer.singleShot(1400, self, lambda: self.copy_btn.setText("Copy"))
