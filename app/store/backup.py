"""Download a complete backup, and go back to one."""
from __future__ import annotations

import copy
import json
import logging
from typing import Any

from .. import clock
from ..errors import InvalidInput, NotFound
from .engine import Change, StoreEngine
from .state import COUNTERS, SCHEMA_VERSION, TABLES, load_state

log = logging.getLogger(__name__)

_NOT_IN_BACKUP = ("recent_requests", "dropped_events", "deleted")
_ESSENTIAL = ("counters", "stock_lots", "sale_bills", "sale_bill_items", "source_documents", "products")


class BackupOps(StoreEngine):
    def export_backup_data(self) -> dict[str, Any]:
        with self._lock:
            backup = {key: value for key, value in self._state.items() if key not in _NOT_IN_BACKUP}
            return copy.deepcopy({**backup, "exported_at": clock.utc_now_iso()})

    def restore_backup(self, backup: Any, request_id: str = "") -> dict[str, int]:
        """Replace all data with a backup. The current data is kept as a backup of its own first."""
        restored = check_backup(backup)
        self.sync_now()  # the safety copy must contain what other servers have just saved
        name = f"{clock.business_now():%Y-%m-%d_%H%M%S_%f}_before_restore"  # never the same twice: nothing may overwrite it
        current = json.dumps(self.export_backup_data(), ensure_ascii=False).encode()
        if self._remote is not None:
            self._remote.write_backup(current, name)
        else:
            self.disk.write_file(f"backups/state_{name}.json", current)
        self.commit("workspace_restored", lambda _state, _ids: Change({"state": restored}), request_id=request_id)
        self.sync_now(compact=True)
        with self._lock:
            return {table: len(self._state[table]) for table in ("products", "stock_lots", "sale_bills", "source_documents")}

    # ---------- Daily copies ----------

    def list_backups(self) -> list[dict[str, Any]]:
        """Copies kept in Drive (or, without Drive, on this computer), newest first."""
        if self._remote is not None:
            files = [(file["name"], int(file.get("size") or 0)) for file in self._remote.list_backups()]
        else:
            files = [(path.name, path.stat().st_size) for path in self.disk.file_path("backups").glob("state_*.json")]
        return [{"name": name, "size_bytes": size} for name, size in sorted(files, reverse=True)]

    def read_backup(self, name: str) -> bytes:
        if name not in {backup["name"] for backup in self.list_backups()}:
            raise NotFound("This backup no longer exists.")
        if self._remote is not None:
            return self._remote.read_backup(name)
        return self.disk.file_path(f"backups/{name}").read_bytes()


def check_backup(backup: Any) -> dict[str, Any]:
    """The backup's data, if it really is one and can be read completely."""
    if (
        not isinstance(backup, dict) or not isinstance(backup.get("stock_movements"), list)
        or not all(isinstance(backup.get(key), dict) for key in _ESSENTIAL)
    ):
        raise InvalidInput("This is not a complete backup file of this app.")
    if int(backup.get("schema_version") or 1) > SCHEMA_VERSION:
        raise InvalidInput("This backup was made by a newer version of the app.")
    known = {"schema_version", "counters", "settings", *TABLES, "doctors", "stock_movements", "ai_usage_log", "ai_usage_totals", "aliases"}
    data = {key: value for key, value in backup.items() if key in known}
    try:
        state = load_state(copy.deepcopy(data))
        lots, bills = state["stock_lots"], state["sale_bills"]
        # Rows that belong to nothing have no effect; older versions could leave some behind.
        state["stock_movements"] = [move for move in state["stock_movements"] if str(move["lot_id"]) in lots]
        state["sale_bill_items"] = {key: item for key, item in state["sale_bill_items"].items() if str(item["bill_id"]) in bills}
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        log.warning("Backup rejected: %r", exc)
        raise InvalidInput("This backup file is damaged and cannot be restored.") from exc
    return {**state, "counters": {name: state["counters"].get(name, 0) for name in COUNTERS}}
