"""Clients & Trust Workbench with empty states, virtualized table, inspector drawer & MAC trust manager."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6 import QtCore, QtWidgets

from .._search import normalize_search_mode
from .animations import CollapsibleDrawer, MotionConfig
from .bridge import CockpitBackend
from .icons import get_icon
from .models import ClientsFilterProxyModel, ClientsTableModel
from .theme import ThemeTokens
from .widgets import (
    CardFrame,
    EmptyStateWidget,
    FlowContainer,
    SegmentedControl,
    StyledComboBox,
    cap_field,
    configure_table_headers,
    confirm_danger,
)

CLIENT_FILTER_TAGS: tuple[tuple[str, str], ...] = (
    ("all", "All"),
    ("online", "Online"),
    ("offline", "Offline"),
    ("admin", "Admin"),
    ("moderator", "Moderator"),
    ("presenter", "Presenter"),
    ("viewer", "Viewer"),
    ("muted", "Muted"),
    ("unmuted", "Unmuted"),
    ("banned", "Banned"),
    ("trusted", "Trusted"),
)

_EXCLUSIVE_PAIRS: dict[str, str] = {
    "online": "offline",
    "offline": "online",
    "muted": "unmuted",
    "unmuted": "muted",
}

SEARCH_MODE_TOGGLE: tuple[tuple[str, str], ...] = (
    ("regular", "Regular"),
    ("fuzzy", "Fuzzy"),
)


class ClientsTrustPage(QtWidgets.QWidget):
    """Manage LAN clients, roles, mutes/bans, paint wipes, admin transfers & trusted MACs."""

    def __init__(
        self,
        backend_getter: Callable[[], CockpitBackend],
        motion: MotionConfig,
        tokens: ThemeTokens,
        task_runner: Any,
        notify: Callable[[str, str], None],
        on_state_mutated: Callable[[], None],
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_backend = backend_getter
        self._motion = motion
        self._tokens = tokens
        self._runner = task_runner
        self._notify = notify
        self._on_mutated = on_state_mutated
        self._selected_client: dict[str, Any] | None = None
        self._all_muted = False
        self._active_filters: set[str] = {"all"}
        self._filter_buttons: dict[str, QtWidgets.QPushButton] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 16)
        root.setSpacing(10)

        hdr = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("Clients", self)
        title.setObjectName("PageTitle")
        hdr.addWidget(title, 1)

        reset_admin_btn = QtWidgets.QPushButton("Reset Admin")
        reset_admin_btn.setObjectName("DangerBtn")
        reset_admin_btn.setMinimumHeight(34)
        reset_admin_btn.setToolTip(
            "Release the current Admin claim so the next Admin QR scan can claim Admin rights."
        )
        reset_admin_btn.clicked.connect(self._reset_admin_claim)
        self.mute_all_btn = QtWidgets.QPushButton("Mute All")
        self.mute_all_btn.setObjectName("WarnBtn")
        self.mute_all_btn.setMinimumHeight(34)
        self.mute_all_btn.clicked.connect(lambda: self._mute_all(not self._all_muted))
        hdr.addWidget(reset_admin_btn)
        hdr.addWidget(self.mute_all_btn)
        root.addLayout(hdr)

        # Search row with Regular / Fuzzy toggle
        f_row = QtWidgets.QHBoxLayout()
        f_row.setSpacing(8)
        self.search_edit = QtWidgets.QLineEdit()
        self.search_edit.setPlaceholderText(
            "Search client name, IP, hostname, MAC, vendor, or last action…"
        )
        self.search_edit.setClearButtonEnabled(True)
        cap_field(self.search_edit, 500)
        self.search_mode_seg = SegmentedControl(
            SEARCH_MODE_TOGGLE,
            self._motion,
            self._tokens,
            self,
            compact=True,
        )
        self.search_mode_seg.setToolTip("Switch between exact substring and fuzzy search")
        self.search_mode_seg.selectionChanged.connect(self._on_search_mode_changed)
        f_row.addWidget(self.search_edit, 1)
        f_row.addWidget(self.search_mode_seg)
        f_row.addStretch(1)
        root.addLayout(f_row)

        # Multi-select filter tag chips (matching Web Admin)
        self.filter_bar_widget = FlowContainer(self, h_spacing=6, v_spacing=6)
        for key, label in CLIENT_FILTER_TAGS:
            chip = QtWidgets.QPushButton(label, self.filter_bar_widget)
            chip.setObjectName("FilterChip")
            chip.setCheckable(True)
            chip.setChecked(key == "all")
            chip.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _c=False, k=key: self.toggle_filter_tag(k))
            self.filter_bar_widget.add_widget(chip)
            self._filter_buttons[key] = chip
        root.addWidget(self.filter_bar_widget)

        # Table / Empty State + slide-out inspector drawer
        mid = QtWidgets.QHBoxLayout()
        mid.setSpacing(12)

        self.model = ClientsTableModel(self)
        self.proxy = ClientsFilterProxyModel(self)
        self.proxy.setSourceModel(self.model)
        self.search_edit.textChanged.connect(self.proxy.set_search)

        self.clients_stack = QtWidgets.QStackedWidget(self)
        self.clients_empty = EmptyStateWidget(
            "clients",
            "No Clients Connected Yet",
            "Scan the QR code on the Home screen from a phone or tablet on the same Wi-Fi to see live clients here.",
            self._tokens,
            action_label="Copy Remote URL",
            on_action=self._copy_remote_url,
            parent=self.clients_stack,
        )
        self.table = QtWidgets.QTableView(self.clients_stack)
        self.table.setModel(self.proxy)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().setVisible(False)
        configure_table_headers(
            self.table.horizontalHeader(),
            stretch_col=7,
            initial_widths={0: 130, 1: 150, 2: 96, 3: 118, 4: 175, 5: 68, 6: 72},
        )
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)

        self.clients_stack.addWidget(self.clients_empty)
        self.clients_stack.addWidget(self.table)
        mid.addWidget(self.clients_stack, 1)

        self.drawer = CollapsibleDrawer(self._motion, expanded_width=310, parent=self)
        self._build_inspector_drawer()
        mid.addWidget(self.drawer)
        root.addLayout(mid, 1)

        root.addWidget(self._build_trusted_macs_card())

    def _build_inspector_drawer(self) -> None:
        lay = QtWidgets.QVBoxLayout(self.drawer)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        top = QtWidgets.QHBoxLayout()
        self.insp_title = QtWidgets.QLabel("Client Inspector", self.drawer)
        self.insp_title.setObjectName("CardTitle")
        close_btn = QtWidgets.QPushButton("", self.drawer)
        close_btn.setObjectName("ToastCloseBtn")
        close_btn.setIcon(get_icon("close", color=self._tokens.muted))
        close_btn.setFixedSize(26, 26)
        close_btn.clicked.connect(lambda: self.drawer.set_open(False))
        top.addWidget(self.insp_title, 1)
        top.addWidget(close_btn)
        lay.addLayout(top)

        self.insp_meta = QtWidgets.QLabel("", self.drawer)
        self.insp_meta.setObjectName("MutedLabel")
        self.insp_meta.setWordWrap(True)
        lay.addWidget(self.insp_meta)

        role_row = QtWidgets.QHBoxLayout()
        self.role_combo = StyledComboBox(self.drawer, min_width=120, max_width=175)
        self.role_combo.addItems(["presenter", "moderator", "viewer"])
        set_role_btn = QtWidgets.QPushButton("Set Role", self.drawer)
        set_role_btn.setObjectName("ChipBtn")
        set_role_btn.clicked.connect(self._apply_role)
        role_row.addWidget(self.role_combo, 1)
        role_row.addWidget(set_role_btn)
        lay.addLayout(role_row)

        mute_row = QtWidgets.QHBoxLayout()
        self.mute_btn = QtWidgets.QPushButton("Mute", self.drawer)
        self.mute_btn.setObjectName("ChipBtn")
        self.mute_btn.clicked.connect(lambda: self._toggle_mute(None))
        mute_5m = QtWidgets.QPushButton("Mute 5m", self.drawer)
        mute_5m.setObjectName("ChipBtn")
        mute_5m.clicked.connect(lambda: self._toggle_mute(300.0))
        mute_row.addWidget(self.mute_btn, 1)
        mute_row.addWidget(mute_5m, 1)
        lay.addLayout(mute_row)

        ban_row = QtWidgets.QHBoxLayout()
        self.ban_btn = QtWidgets.QPushButton("Ban Client", self.drawer)
        self.ban_btn.setObjectName("DangerBtn")
        self.ban_btn.clicked.connect(self._toggle_ban)
        clear_ink = QtWidgets.QPushButton("Clear Paints", self.drawer)
        clear_ink.setObjectName("WarnBtn")
        clear_ink.clicked.connect(self._clear_client_paints)
        ban_row.addWidget(self.ban_btn, 1)
        ban_row.addWidget(clear_ink, 1)
        lay.addLayout(ban_row)

        self.trust_client_btn = QtWidgets.QPushButton("Trust Client MAC", self.drawer)
        self.trust_client_btn.setObjectName("ChipBtn")
        self.trust_client_btn.setIcon(get_icon("shield", color=self._tokens.ok))
        self.trust_client_btn.clicked.connect(self._trust_selected_mac)
        lay.addWidget(self.trust_client_btn)

        self.transfer_pass = QtWidgets.QLineEdit(self.drawer)
        self.transfer_pass.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.transfer_pass.setPlaceholderText("Optional transfer password")
        self.transfer_btn = QtWidgets.QPushButton("Transfer Admin Role", self.drawer)
        self.transfer_btn.setObjectName("PrimaryBtn")
        self.transfer_btn.clicked.connect(self._transfer_admin)
        lay.addWidget(self.transfer_pass)
        lay.addWidget(self.transfer_btn)
        lay.addStretch(1)

    def _build_trusted_macs_card(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Persistent Trusted MACs",
            "Quick-add a connected device's MAC or enter a MAC manually (LAN segment visibility only).",
        )
        add_row = QtWidgets.QHBoxLayout()
        add_row.setSpacing(8)
        self.connected_mac_combo = StyledComboBox(min_width=175, max_width=240)
        self.connected_mac_combo.currentIndexChanged.connect(self._on_pick_connected_mac)

        self.manual_mac_edit = QtWidgets.QLineEdit()
        self.manual_mac_edit.setPlaceholderText("AA:BB:CC:DD:EE:FF")
        cap_field(self.manual_mac_edit, 200)
        self.mac_label_edit = QtWidgets.QLineEdit()
        self.mac_label_edit.setPlaceholderText("Optional device label")
        cap_field(self.mac_label_edit, 220)
        add_btn = QtWidgets.QPushButton("Trust MAC")
        add_btn.setObjectName("PrimaryBtn")
        add_btn.clicked.connect(self._trust_manual_mac)
        for w in (self.connected_mac_combo, self.manual_mac_edit, self.mac_label_edit, add_btn):
            add_row.addWidget(w)
        add_row.addStretch(1)
        card.body_layout.addLayout(add_row)

        self.trusted_stack = QtWidgets.QStackedWidget(card)
        self.trusted_stack.setMaximumHeight(92)
        self.trusted_empty = QtWidgets.QLabel(
            "No trusted MAC addresses saved yet. Returning trusted devices automatically bypass 'muted' join policy.",
            self.trusted_stack,
        )
        self.trusted_empty.setObjectName("MutedLabel")
        self.trusted_empty.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

        list_wrap = QtWidgets.QWidget(self.trusted_stack)
        list_row = QtWidgets.QHBoxLayout(list_wrap)
        list_row.setContentsMargins(0, 0, 0, 0)
        self.trusted_list = QtWidgets.QListWidget(list_wrap)
        untrust_btn = QtWidgets.QPushButton("Remove Selected", list_wrap)
        untrust_btn.setObjectName("DangerBtn")
        untrust_btn.clicked.connect(self._untrust_selected)
        list_row.addWidget(self.trusted_list, 1)
        list_row.addWidget(untrust_btn, 0, QtCore.Qt.AlignmentFlag.AlignTop)

        self.trusted_stack.addWidget(self.trusted_empty)
        self.trusted_stack.addWidget(list_wrap)
        card.body_layout.addWidget(self.trusted_stack)
        return card

    def set_default_search_mode(self, mode: str) -> None:
        norm = normalize_search_mode(mode)
        self.search_mode_seg.set_current(norm, emit=False)
        self.proxy.set_fuzzy(norm == "fuzzy")

    def _on_search_mode_changed(self, mode: str) -> None:
        self.proxy.set_fuzzy(normalize_search_mode(mode) == "fuzzy")

    def toggle_filter_tag(self, key: str) -> None:
        norm = key.strip().lower()
        if norm == "all":
            self._active_filters = {"all"}
        else:
            self._active_filters.discard("all")
            if norm in self._active_filters:
                self._active_filters.discard(norm)
            else:
                opposite = _EXCLUSIVE_PAIRS.get(norm)
                if opposite:
                    self._active_filters.discard(opposite)
                self._active_filters.add(norm)
            if not self._active_filters:
                self._active_filters = {"all"}
        for k, btn in self._filter_buttons.items():
            btn.setChecked(k in self._active_filters)
        self.proxy.set_status_filters(self._active_filters)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.search_mode_seg.set_theme(tokens)
        self.clients_empty.set_theme(tokens)
        self.trust_client_btn.setIcon(get_icon("shield", color=tokens.ok))

    def _copy_remote_url(self) -> None:
        url = self._get_backend().remote_url
        if url:
            QtWidgets.QApplication.clipboard().setText(url)
            self._notify("Copied Remote URL to clipboard.", "ok")

    def refresh(self, snapshot: dict[str, Any]) -> None:
        self._all_muted = bool(snapshot.get("clients_muted"))
        self.mute_all_btn.setText("Unmute All" if self._all_muted else "Mute All")
        self.mute_all_btn.setObjectName("PrimaryBtn" if self._all_muted else "WarnBtn")
        self.mute_all_btn.style().unpolish(self.mute_all_btn)
        self.mute_all_btn.style().polish(self.mute_all_btn)

        clients = [c for c in (snapshot.get("clients") or []) if isinstance(c, dict)]
        prev_ip = str(self._selected_client.get("ip") or "") if self._selected_client else ""
        self.model.set_clients(clients)
        self.clients_stack.setCurrentWidget(self.table if clients else self.clients_empty)

        prev_pick = self.connected_mac_combo.currentData()
        self.connected_mac_combo.blockSignals(True)
        self.connected_mac_combo.clear()
        self.connected_mac_combo.addItem("Pick connected device…", "")
        for c in clients:
            mac = str(c.get("mac") or "").strip()
            if mac and mac.lower() != "unavailable":
                name = str(c.get("display_name") or c.get("ip") or "")
                vendor = str(c.get("mac_vendor") or "")
                lbl = f"{name} · {mac}" + (f" ({vendor})" if vendor else "")
                self.connected_mac_combo.addItem(lbl, mac)
        if prev_pick:
            idx = self.connected_mac_combo.findData(prev_pick)
            if idx >= 0:
                self.connected_mac_combo.setCurrentIndex(idx)
        self.connected_mac_combo.blockSignals(False)

        trusted = snapshot.get("trusted_devices") or snapshot.get("trusted_macs") or []
        self.trusted_list.clear()
        for item in trusted:
            if isinstance(item, dict):
                mac = str(item.get("mac") or "")
                lbl = str(item.get("label") or "")
                txt = f"{mac} — {lbl}" if lbl else mac
            else:
                mac = str(item)
                txt = mac
            lw_item = QtWidgets.QListWidgetItem(txt)
            lw_item.setData(QtCore.Qt.ItemDataRole.UserRole, mac)
            self.trusted_list.addItem(lw_item)
        self.trusted_stack.setCurrentIndex(1 if trusted else 0)

        if prev_ip:
            match = next((c for c in clients if str(c.get("ip") or "") == prev_ip), None)
            if match is not None:
                self._populate_inspector(match)

    def _on_selection_changed(self) -> None:
        idxs = self.table.selectionModel().selectedRows()
        if not idxs:
            return
        src = self.proxy.mapToSource(idxs[0])
        client = self.model.client_at(src.row())
        if client is not None:
            self._populate_inspector(client)
            self.drawer.set_open(True)

    def _populate_inspector(self, c: dict[str, Any]) -> None:
        self._selected_client = c
        name = str(c.get("display_name") or c.get("ip") or "Client")
        ip = str(c.get("ip") or "")
        mac = str(c.get("mac") or "unavailable")
        vendor = str(c.get("mac_vendor") or "Unknown vendor")
        rand_note = " (Randomized MAC)" if c.get("mac_randomized") else ""
        self.insp_title.setText(name)
        self.insp_meta.setText(
            f"IP: {ip}\nMAC: {mac}{rand_note}\nVendor: {vendor}\n"
            f"Requests/min: {c.get('requests_per_min', 0)} · Strokes: {c.get('stroke_count', 0)}"
        )
        role = str(c.get("role") or "presenter").lower()
        if role in ("presenter", "moderator", "viewer"):
            self.role_combo.setCurrentText(role)
        self.mute_btn.setText("Unmute" if c.get("muted") else "Mute")
        self.ban_btn.setText("Unban Client" if c.get("banned") else "Ban Client")
        can_trust = bool(mac and mac.lower() != "unavailable")
        self.trust_client_btn.setEnabled(can_trust)
        self.trust_client_btn.setText("Untrust MAC" if c.get("trusted") else "Trust Client MAC")
        is_host = bool(c.get("is_host"))
        self.transfer_btn.setEnabled(not is_host and not bool(c.get("is_admin")))

    def _on_pick_connected_mac(self, index: int) -> None:
        mac = str(self.connected_mac_combo.itemData(index) or "")
        if mac:
            self.manual_mac_edit.setText(mac)

    def _mute_all(self, muted: bool) -> None:
        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify("Muted all clients." if muted else "Unmuted all clients.", "info")

        self._runner.submit(
            lambda: self._get_backend().mute_all(muted),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _apply_role(self) -> None:
        if not self._selected_client:
            return
        ip = str(self._selected_client.get("ip") or "")
        role = self.role_combo.currentText()

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"Set {ip} role to {role}.", "ok")

        self._runner.submit(
            lambda: self._get_backend().set_client_role(ip, role),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _toggle_mute(self, duration_s: float | None) -> None:
        if not self._selected_client:
            return
        ip = str(self._selected_client.get("ip") or "")
        want = True if duration_s is not None else (not bool(self._selected_client.get("muted")))

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"{'Muted' if want else 'Unmuted'} {ip}.", "info")

        self._runner.submit(
            lambda: self._get_backend().mute_client(ip, want, duration_s=duration_s),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _toggle_ban(self) -> None:
        if not self._selected_client:
            return
        ip = str(self._selected_client.get("ip") or "")
        want = not bool(self._selected_client.get("banned"))
        if want and not confirm_danger(
            self, "Ban Client?", f"Immediately block {ip} from this session?", confirm_label="Ban"
        ):
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"{'Banned' if want else 'Unbanned'} {ip}.", "warn")

        self._runner.submit(
            lambda: self._get_backend().ban_client(ip, want),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _clear_client_paints(self) -> None:
        if not self._selected_client:
            return
        ip = str(self._selected_client.get("ip") or "")

        def _done(n: Any) -> None:
            self._on_mutated()
            self._notify(f"Removed {n} stroke(s) from {ip}.", "ok")

        self._runner.submit(
            lambda: self._get_backend().clear_client_paints(ip),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _trust_selected_mac(self) -> None:
        if not self._selected_client:
            return
        mac = str(self._selected_client.get("mac") or "")
        label = str(self._selected_client.get("display_name") or "")
        currently_trusted = bool(self._selected_client.get("trusted"))
        fn = (
            (lambda: self._get_backend().untrust_mac(mac))
            if currently_trusted
            else (lambda: self._get_backend().trust_mac(mac, label=label))
        )

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"Updated trust for {mac}.", "ok")

        self._runner.submit(fn, on_done=_done, on_error=lambda e: self._notify(e, "err"))

    def _transfer_admin(self) -> None:
        if not self._selected_client:
            return
        ip = str(self._selected_client.get("ip") or "")
        pw = self.transfer_pass.text().strip() or None

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"Admin transfer sent to {ip}.", "ok")

        self._runner.submit(
            lambda: self._get_backend().transfer_admin(ip, password=pw),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _trust_manual_mac(self) -> None:
        mac = self.manual_mac_edit.text().strip()
        label = self.mac_label_edit.text().strip()
        if not mac:
            self._notify("Enter or pick a MAC address first.", "warn")
            return

        def _done(_r: Any) -> None:
            self.manual_mac_edit.clear()
            self.mac_label_edit.clear()
            self._on_mutated()
            self._notify(f"Trusted MAC {mac}.", "ok")

        self._runner.submit(
            lambda: self._get_backend().trust_mac(mac, label=label),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _untrust_selected(self) -> None:
        item = self.trusted_list.currentItem()
        if item is None:
            return
        mac = str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "")
        if not mac:
            return
        if not confirm_danger(
            self,
            "Remove Trusted MAC?",
            f"Remove {mac} from the persistent trusted devices store?",
            confirm_label="Remove",
        ):
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"Removed trusted MAC {mac}.", "info")

        self._runner.submit(
            lambda: self._get_backend().untrust_mac(mac),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _reset_admin_claim(self) -> None:
        if not confirm_danger(
            self,
            "Reset Claimed Admin?",
            "Clears the active Admin claim so the next Admin QR scan can claim Admin rights.",
            confirm_label="Reset Admin",
        ):
            return
        self._runner.submit(
            lambda: self._get_backend().reset_admin_claim(),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify("Admin claim reset. Next Admin QR scan can claim Admin.", "ok"),
            ),
            on_error=lambda e: self._notify(e, "err"),
        )
