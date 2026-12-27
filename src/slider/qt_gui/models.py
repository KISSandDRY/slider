"""Virtualized Qt 6 item models for Clients, Spooled Logs, Q&A Queue, and Moderation Audit."""

from __future__ import annotations

from typing import Any

from PySide6 import QtCore, QtGui

from .._search import matches_query

_INVALID_INDEX = QtCore.QModelIndex()

CLIENT_COLUMNS: tuple[str, ...] = (
    "Status",
    "Client",
    "Role",
    "IP",
    "MAC / Vendor",
    "Rate",
    "Strokes",
    "Last Action",
)


class ClientsTableModel(QtCore.QAbstractTableModel):
    """High-performance table model for connected/historical LAN clients."""

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._rows: list[dict[str, Any]] = []

    def set_clients(self, clients: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self._rows = [dict(c) for c in clients if isinstance(c, dict)]
        self.endResetModel()

    def client_at(self, row: int) -> dict[str, Any] | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def rowCount(
        self, parent: QtCore.QModelIndex | QtCore.QPersistentModelIndex = _INVALID_INDEX
    ) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(
        self, parent: QtCore.QModelIndex | QtCore.QPersistentModelIndex = _INVALID_INDEX
    ) -> int:
        return 0 if parent.isValid() else len(CLIENT_COLUMNS)

    def headerData(
        self,
        section: int,
        orientation: QtCore.Qt.Orientation,
        role: int = int(QtCore.Qt.ItemDataRole.DisplayRole),
    ) -> Any:
        if (
            role == int(QtCore.Qt.ItemDataRole.DisplayRole)
            and orientation == QtCore.Qt.Orientation.Horizontal
            and 0 <= section < len(CLIENT_COLUMNS)
        ):
            return CLIENT_COLUMNS[section]
        return None

    def data(
        self,
        index: QtCore.QModelIndex | QtCore.QPersistentModelIndex,
        role: int = int(QtCore.Qt.ItemDataRole.DisplayRole),
    ) -> Any:
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        c = self._rows[index.row()]
        col = index.column()
        if role == int(QtCore.Qt.ItemDataRole.UserRole):
            return c
        if role == int(QtCore.Qt.ItemDataRole.ForegroundRole) and col == 0:
            if c.get("banned"):
                return QtGui.QColor("#ef4444")
            if c.get("muted"):
                return QtGui.QColor("#f59e0b")
            return QtGui.QColor("#22c55e" if c.get("online") else "#98a2b3")
        if role != int(QtCore.Qt.ItemDataRole.DisplayRole):
            return None
        return self._format_cell(c, col)

    @staticmethod
    def _format_cell(c: dict[str, Any], col: int) -> str:
        if col == 0:
            flags = ["Online" if c.get("online") else "Offline"]
            if c.get("is_host"):
                flags.append("Host")
            if c.get("is_admin"):
                flags.append("Admin")
            if c.get("banned"):
                flags.append("Banned")
            elif c.get("muted"):
                flags.append("Muted")
            return " · ".join(flags)
        if col == 1:
            name = str(c.get("display_name") or c.get("hostname") or c.get("ip") or "Client")
            host = str(c.get("hostname") or "")
            return f"{name} ({host})" if host and host != name else name
        if col == 2:
            return str(c.get("role") or ("admin" if c.get("is_admin") else "presenter"))
        if col == 3:
            return str(c.get("ip") or "")
        if col == 4:
            mac = str(c.get("mac") or "unavailable")
            vendor = str(c.get("vendor") or c.get("mac_vendor") or "")
            rand = " [Rand]" if c.get("mac_randomized") else ""
            trusted = " [Trusted]" if c.get("trusted") else ""
            if vendor and mac != "unavailable":
                return f"{mac} ({vendor}){rand}{trusted}"
            return f"{mac}{rand}{trusted}"
        if col == 5:
            raw_rate = c.get("action_rate")
            if raw_rate is None:
                raw_rate = c.get("requests_per_min") or 0
            return f"{int(raw_rate)}/m"
        if col == 6:
            raw_strokes = c.get("paint_strokes")
            if raw_strokes is None:
                raw_strokes = c.get("stroke_count") or 0
            return str(int(raw_strokes))
        if col == 7:
            return str(c.get("last_action") or "-")
        return ""


_ROLE_TAGS = frozenset(("admin", "moderator", "presenter", "viewer"))


class ClientsFilterProxyModel(QtCore.QSortFilterProxyModel):
    """Regular/Fuzzy search + multi-tag status/role filter proxy over ``ClientsTableModel``."""

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._query = ""
        self._fuzzy = False
        self._status_filters: set[str] = {"all"}

    def _refresh_filter(self, mutate: object) -> None:
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            mutate()  # type: ignore[operator]
            self.endFilterChange()
        else:
            mutate()  # type: ignore[operator]
            self.invalidateFilter()

    @property
    def is_fuzzy(self) -> bool:
        return self._fuzzy

    @property
    def active_filters(self) -> frozenset[str]:
        return frozenset(self._status_filters)

    def set_search(self, query: str) -> None:
        q = (query or "").strip()

        def _mut() -> None:
            self._query = q

        self._refresh_filter(_mut)

    def set_fuzzy(self, fuzzy: bool) -> None:
        want = bool(fuzzy)
        if want == self._fuzzy:
            return

        def _mut() -> None:
            self._fuzzy = want

        self._refresh_filter(_mut)

    def set_status_filters(self, filters: set[str] | frozenset[str]) -> None:
        cleaned = {f.strip().lower() for f in filters if f and f.strip()}
        if not cleaned or "all" in cleaned:
            cleaned = {"all"}

        def _mut() -> None:
            self._status_filters = cleaned

        self._refresh_filter(_mut)

    def set_status_filter(self, status_filter: str) -> None:
        key = (status_filter or "all").strip().lower()
        self.set_status_filters({"all"} if key in ("", "all") else {key})

    def _client_haystack(self, c: dict[str, Any]) -> str:
        return " ".join(
            str(c.get(k) or "")
            for k in (
                "ip",
                "display_name",
                "hostname",
                "mac",
                "vendor",
                "mac_vendor",
                "device",
                "role",
                "last_action",
            )
        )

    def filterAcceptsRow(
        self, source_row: int, source_parent: QtCore.QModelIndex | QtCore.QPersistentModelIndex
    ) -> bool:
        model = self.sourceModel()
        if not isinstance(model, ClientsTableModel):
            return True
        c = model.client_at(source_row)
        if c is None:
            return False

        tags = self._status_filters
        if "all" not in tags:
            if "online" in tags and not c.get("online"):
                return False
            if "offline" in tags and c.get("online"):
                return False
            if "muted" in tags and not c.get("muted"):
                return False
            if "unmuted" in tags and c.get("muted"):
                return False
            if "banned" in tags and not c.get("banned"):
                return False
            if "trusted" in tags and not c.get("trusted"):
                return False
            role_tags = tags & _ROLE_TAGS
            if role_tags:
                role = str(c.get("role") or ("admin" if c.get("is_admin") else "presenter")).lower()
                if role not in role_tags:
                    return False

        if not self._query:
            return True
        matched, _score = matches_query(self._query, self._client_haystack(c), fuzzy=self._fuzzy)
        return matched

    def lessThan(
        self,
        source_left: QtCore.QModelIndex | QtCore.QPersistentModelIndex,
        source_right: QtCore.QModelIndex | QtCore.QPersistentModelIndex,
    ) -> bool:
        if self._fuzzy and self._query:
            model = self.sourceModel()
            if isinstance(model, ClientsTableModel):
                left_c = model.client_at(source_left.row())
                right_c = model.client_at(source_right.row())
                if left_c is not None and right_c is not None:
                    _, s_left = matches_query(self._query, self._client_haystack(left_c), fuzzy=True)
                    _, s_right = matches_query(self._query, self._client_haystack(right_c), fuzzy=True)
                    if s_left != s_right:
                        # Higher fuzzy score ranks first
                        return s_left > s_right
        return bool(super().lessThan(source_left, source_right))


class LogsListModel(QtCore.QAbstractListModel):
    """Virtualized list model for spooled server log entries."""

    def __init__(self, *, max_entries: int = 2000, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._entries: list[dict[str, Any]] = []
        self._max_entries = max_entries

    def replace_entries(self, entries: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self._entries = list(entries[-self._max_entries :])
        self.endResetModel()

    def append_entries(self, entries: list[dict[str, Any]]) -> None:
        if not entries:
            return
        start = len(self._entries)
        end = start + len(entries) - 1
        self.beginInsertRows(QtCore.QModelIndex(), start, end)
        self._entries.extend(entries)
        self.endInsertRows()
        if len(self._entries) > self._max_entries:
            overflow = len(self._entries) - self._max_entries
            self.beginRemoveRows(QtCore.QModelIndex(), 0, overflow - 1)
            del self._entries[:overflow]
            self.endRemoveRows()

    def clear(self) -> None:
        self.beginResetModel()
        self._entries.clear()
        self.endResetModel()

    def all_entries(self) -> list[dict[str, Any]]:
        return list(self._entries)

    def rowCount(
        self, parent: QtCore.QModelIndex | QtCore.QPersistentModelIndex = _INVALID_INDEX
    ) -> int:
        return 0 if parent.isValid() else len(self._entries)

    def data(
        self,
        index: QtCore.QModelIndex | QtCore.QPersistentModelIndex,
        role: int = int(QtCore.Qt.ItemDataRole.DisplayRole),
    ) -> Any:
        if not index.isValid() or not (0 <= index.row() < len(self._entries)):
            return None
        e = self._entries[index.row()]
        lvl = str(e.get("level") or "INFO").upper()
        if role == int(QtCore.Qt.ItemDataRole.DisplayRole):
            ts = str(e.get("time") or e.get("ts") or "")
            mod = str(e.get("logger") or e.get("module") or "slider")
            msg = str(e.get("message") or e.get("msg") or "")
            return f"{ts} [{lvl:<7}] {mod:<20} {msg}"
        if role == int(QtCore.Qt.ItemDataRole.ForegroundRole):
            if lvl in ("ERROR", "CRITICAL"):
                return QtGui.QColor("#f87171")
            if lvl == "WARNING":
                return QtGui.QColor("#fbbf24")
            if lvl == "DEBUG":
                return QtGui.QColor("#94a3b8")
        return None
