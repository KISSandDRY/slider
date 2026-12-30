"""Opt-in GitHub Releases Updater dialog with release notes, SHA-256 verification & safe download."""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Any
import webbrowser

from PySide6 import QtCore, QtWidgets

from .. import __version__, format_version
from ..updates import (
    AssetDownloadResult,
    ReleaseAsset,
    UpdateCheckResult,
    check_github_releases,
    download_and_verify_asset,
    fetch_sha256_manifest,
)
from .animations import AnimatedProgressBar, MotionConfig, animate_dialog_entrance
from .dialogs import center_on_parent
from .icons import qt_text
from .widgets import ToggleSwitch, configure_table_headers


class UpdaterDialog(QtWidgets.QDialog):
    """Explicit opt-in GitHub Releases checker & verified asset downloader."""

    _progress_signal = QtCore.Signal(int, int)

    def __init__(
        self,
        motion: MotionConfig,
        task_runner: Any,
        *,
        include_prerelease: bool = False,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Slider Updates (GitHub Releases)")
        self.setModal(True)
        self.resize(660, 560)
        self._motion = motion
        self._runner = task_runner
        self._include_prerelease = include_prerelease
        self._result: UpdateCheckResult | None = None
        self._manifest: dict[str, str] = {}
        self._cancel_event = threading.Event()
        self._progress_signal.connect(self._on_progress)
        self._build_ui()
        center_on_parent(self, parent)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        animate_dialog_entrance(self, self._motion)

    def _build_ui(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        container = QtWidgets.QWidget(self)
        outer.addWidget(container)

        lay = QtWidgets.QVBoxLayout(container)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        hdr = QtWidgets.QHBoxLayout()
        title_col = QtWidgets.QVBoxLayout()
        t = QtWidgets.QLabel("GitHub Releases Updater", container)
        t.setObjectName("PageTitle")
        cur = QtWidgets.QLabel(f"Installed version: {format_version()}", container)
        cur.setObjectName("MutedLabel")
        title_col.addWidget(t)
        title_col.addWidget(cur)
        hdr.addLayout(title_col, 1)

        self.pre_chk = ToggleSwitch("Include pre-releases", motion=self._motion, parent=container)
        self.pre_chk.setChecked(self._include_prerelease)
        self.check_btn = QtWidgets.QPushButton("Check Now", container)
        self.check_btn.setObjectName("PrimaryBtn")
        self.check_btn.clicked.connect(self.check_now)
        hdr.addWidget(self.pre_chk)
        hdr.addWidget(self.check_btn)
        lay.addLayout(hdr)

        self.status_lbl = QtWidgets.QLabel(
            "Privacy notice: Slider never contacts GitHub unless you opt in or click 'Check Now'. "
            "Updates install only from published GitHub Releases.",
            container,
        )
        self.status_lbl.setWordWrap(True)
        lay.addWidget(self.status_lbl)

        self.notes_view = QtWidgets.QTextBrowser(container)
        self.notes_view.setOpenExternalLinks(True)
        self.notes_view.setPlaceholderText("Release notes will appear here after checking…")
        lay.addWidget(self.notes_view, 1)

        # Dev-only collapsible section for unreleased commits ahead on main
        self.dev_commits_box = QtWidgets.QFrame(container)
        self.dev_commits_box.setObjectName("SubCard")
        self.dev_commits_box.setVisible(False)
        dev_lay = QtWidgets.QVBoxLayout(self.dev_commits_box)
        dev_lay.setContentsMargins(12, 8, 12, 10)
        dev_lay.setSpacing(6)
        dev_hdr = QtWidgets.QHBoxLayout()
        self.dev_commits_toggle = QtWidgets.QPushButton(
            "▸ Unreleased Dev Commits on main", self.dev_commits_box
        )
        self.dev_commits_toggle.setObjectName("GhostBtn")
        self.dev_commits_toggle.setCheckable(True)
        self.dev_commits_toggle.setChecked(False)
        self.dev_commits_toggle.toggled.connect(self._toggle_dev_commits)
        self.compare_btn = QtWidgets.QPushButton("Compare on GitHub", self.dev_commits_box)
        self.compare_btn.setObjectName("GhostBtn")
        self.compare_btn.setVisible(False)
        self.compare_btn.clicked.connect(self._open_compare)
        dev_hdr.addWidget(self.dev_commits_toggle, 1)
        dev_hdr.addWidget(self.compare_btn)
        dev_lay.addLayout(dev_hdr)

        self.dev_commits_view = QtWidgets.QTextBrowser(self.dev_commits_box)
        self.dev_commits_view.setMaximumHeight(120)
        self.dev_commits_view.setVisible(False)
        dev_lay.addWidget(self.dev_commits_view)
        lay.addWidget(self.dev_commits_box)

        self.assets_table = QtWidgets.QTableWidget(0, 3, container)
        self.assets_table.setHorizontalHeaderLabels(["Release Asset", "Size", "SHA-256"])
        configure_table_headers(
            self.assets_table.horizontalHeader(),
            stretch_col=2,
            initial_widths={0: 230, 1: 90},
        )
        self.assets_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.assets_table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.assets_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.assets_table.verticalHeader().setVisible(False)
        self.assets_table.setMaximumHeight(130)
        lay.addWidget(self.assets_table)

        self.progress = AnimatedProgressBar(self._motion, container)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        lay.addWidget(self.progress)

        btns = QtWidgets.QHBoxLayout()
        self.open_rel_btn = QtWidgets.QPushButton(qt_text("Open Release Page"), container)
        self.open_rel_btn.setAutoDefault(False)
        self.open_rel_btn.setEnabled(False)
        self.open_rel_btn.clicked.connect(self._open_release)
        self.dl_btn = QtWidgets.QPushButton(qt_text("Download & Verify Selected"), container)
        self.dl_btn.setObjectName("PrimaryBtn")
        self.dl_btn.setAutoDefault(False)
        self.dl_btn.setEnabled(False)
        self.dl_btn.clicked.connect(self._download_selected)
        close_btn = QtWidgets.QPushButton("Close", container)
        close_btn.setAutoDefault(False)
        close_btn.clicked.connect(self._on_close)
        btns.addWidget(self.open_rel_btn)
        btns.addWidget(self.dl_btn)
        btns.addStretch(1)
        btns.addWidget(close_btn)
        lay.addLayout(btns)

    def check_now(self) -> None:
        self.check_btn.setEnabled(False)
        self.status_lbl.setText("Checking GitHub Releases over HTTPS…")
        include_pre = self.pre_chk.isChecked()

        def _work() -> tuple[UpdateCheckResult, dict[str, str]]:
            res = check_github_releases(
                current_version=__version__,
                include_prerelease=include_pre,
                timeout=8.0,
                check_commits=True,
            )
            manifest: dict[str, str] = {}
            if res.update_available and res.sha256_manifest_url:
                manifest = fetch_sha256_manifest(res.sha256_manifest_url, timeout=8.0)
            return res, manifest

        def _done(payload: Any) -> None:
            self.check_btn.setEnabled(True)
            res, manifest = payload
            self._result = res
            self._manifest = manifest
            self._render_result(res)

        def _err(msg: str) -> None:
            self.check_btn.setEnabled(True)
            self.status_lbl.setText(f"Update check failed: {msg}")

        self._runner.submit(_work, on_done=_done, on_error=_err)

    def _render_result(self, res: UpdateCheckResult) -> None:
        self._result = res
        if res.error:
            self.status_lbl.setText(res.error)
            self.dl_btn.setEnabled(False)
            self.dev_commits_box.setVisible(False)
            return
        if res.update_available:
            self.status_lbl.setText(
                f"New release available: v{res.latest_version} (installed v{res.current_version}). "
                "Downloads save safely to a folder you choose without interrupting your session."
            )
        elif res.local_ahead:
            self.status_lbl.setText(
                f"Your installed version (v{res.current_version}) is ahead of the latest published "
                f"GitHub Release (v{res.latest_version})."
            )
        elif res.commits_ahead > 0:
            self.status_lbl.setText(
                f"You are on the latest release (v{res.current_version}). "
                f"{res.commits_ahead} unreleased dev commit(s) exist on main — updates install only when a new release is published."
            )
        else:
            self.status_lbl.setText(f"You are up to date (v{res.current_version}).")
        self.notes_view.setMarkdown(
            res.release_notes or f"### Slider v{res.latest_version}\nNo release notes provided."
        )
        self.open_rel_btn.setEnabled(bool(res.release_url))

        # Dev commits collapsible section (informational only; does not enable updates)
        if res.commits_ahead > 0 or res.dev_commits:
            count = res.commits_ahead or len(res.dev_commits)
            self.dev_commits_box.setVisible(True)
            self.dev_commits_toggle.setChecked(False)
            self.dev_commits_toggle.setText(
                f"▸ Unreleased Dev Commits on main (+{count}) — Dev info only"
            )
            lines = [
                f"- `{c.sha}` {c.message}" + (f" ({c.date})" if c.date else "") for c in res.dev_commits
            ]
            self.dev_commits_view.setMarkdown(
                "\n".join(lines) if lines else f"{count} commit(s) ahead on `main`."
            )
            self.dev_commits_view.setVisible(False)
            self.compare_btn.setVisible(bool(res.compare_url))
        else:
            self.dev_commits_box.setVisible(False)

        self.assets_table.setRowCount(len(res.assets))
        for r, asset in enumerate(res.assets):
            sha = asset.sha256 or self._manifest.get(asset.name, "")
            size_mb = (
                f"{asset.size / (1024 * 1024):.1f} MB"
                if asset.size >= 1024 * 1024
                else f"{asset.size // 1024} KB"
            )
            self.assets_table.setItem(r, 0, QtWidgets.QTableWidgetItem(asset.name))
            self.assets_table.setItem(r, 1, QtWidgets.QTableWidgetItem(size_mb))
            self.assets_table.setItem(
                r, 2, QtWidgets.QTableWidgetItem(sha[:16] + "…" if sha else "unverified")
            )
        # Strictly enable release download ONLY when a newer GitHub Release is available
        self.dl_btn.setEnabled(bool(res.update_available and res.assets))
        self.dl_btn.setToolTip(
            "Download and verify selected release asset"
            if res.update_available
            else "No newer GitHub Release is available (dev commits are not auto-installed)."
        )

    def _toggle_dev_commits(self, checked: bool) -> None:
        self.dev_commits_view.setVisible(checked)
        if self._result is not None:
            count = self._result.commits_ahead or len(self._result.dev_commits)
            arrow = "▾" if checked else "▸"
            self.dev_commits_toggle.setText(
                f"{arrow} Unreleased Dev Commits on main (+{count}) — Dev info only"
            )

    def _open_compare(self) -> None:
        if self._result and self._result.compare_url:
            webbrowser.open(self._result.compare_url)

    def _open_release(self) -> None:
        if self._result and self._result.release_url:
            webbrowser.open(self._result.release_url)

    def _download_selected(self) -> None:
        if not self._result or not self._result.assets:
            return
        row = self.assets_table.currentRow()
        if row < 0:
            row = 0
        asset: ReleaseAsset = self._result.assets[row]
        dest_dir = QtWidgets.QFileDialog.getExistingDirectory(
            self, "Choose Safe Download Folder (will not overwrite active session)"
        )
        if not dest_dir:
            return
        expected_sha = asset.sha256 or self._manifest.get(asset.name, "")
        self._cancel_event.clear()
        self.dl_btn.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setValue(0)
        self.status_lbl.setText(f"Downloading {asset.name}…")

        def _work() -> AssetDownloadResult:
            return download_and_verify_asset(
                asset,
                Path(dest_dir),
                expected_sha256=expected_sha,
                on_progress=lambda rcv, tot: self._progress_signal.emit(rcv, tot),
                cancel_event=self._cancel_event,
            )

        def _done(dl: Any) -> None:
            self.dl_btn.setEnabled(True)
            if dl.ok:
                badge = "SHA-256 verified" if dl.verified else f"SHA-256: {dl.sha256[:16]}…"
                self.progress.setValueAnimated(100)
                self.status_lbl.setText(f"Downloaded to {dl.path} ({badge}).")
            else:
                self.status_lbl.setText(f"Download failed: {dl.error}")

        self._runner.submit(_work, on_done=_done, on_error=lambda e: self.status_lbl.setText(str(e)))

    def _on_progress(self, received: int, total: int) -> None:
        if total > 0:
            pct = min(100, int((received / total) * 100))
            self.progress.setValueAnimated(pct)

    def _on_close(self) -> None:
        self._cancel_event.set()
        self.accept()
