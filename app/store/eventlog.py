"""Building blocks of the event log: one event, and the snapshot that a state is built from."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

_EVENT_FILE = re.compile(r"^(\d{1,12})_([0-9A-Za-z]+)\.json$")


@dataclass(frozen=True)
class Entry:
    """One event. Everybody replays events in ``order``, so everybody gets the same result."""

    event_id: str
    seq: int
    raw: bytes
    created: str = ""  # set by Drive; empty while the event exists on this computer only

    @property
    def order(self) -> tuple[int, str, str]:
        return self.seq, self.created or "~", self.event_id

    @property
    def file_name(self) -> str:
        return f"{self.seq:08d}_{self.event_id}.json"

    def event(self) -> dict[str, Any]:
        """A fresh copy each time, because applying an event may keep and change parts of it."""
        return {**json.loads(self.raw), "seq": self.seq}


def parse_file_name(name: str) -> tuple[int, str] | None:
    match = _EVENT_FILE.match(name)
    return (int(match.group(1)), match.group(2)) if match else None


@dataclass(frozen=True)
class Snapshot:
    """A stored state together with the events that are already part of it."""

    raw: bytes = b""
    ids: tuple[str, ...] = ()
    floor: int = 0  # written by an older version: every event up to this number counts as included
    file_id: str = ""
    fingerprint: str = ""
    backup_day: str = ""

    @classmethod
    def parse(cls, raw: bytes, file_id: str = "", fingerprint: str = "") -> Snapshot:
        """Raises ValueError when the content is damaged."""
        state = json.loads(raw)
        if not isinstance(state, dict) or "stock_movements" not in state:
            raise ValueError("not a workspace file")
        sync, last = state.get("sync") or {}, int(state.get("last_event_seq") or 0)
        # An older version copies "sync" along unchanged, so it only counts if it matches the state.
        floor = 0 if sync.get("at_seq") == last else last
        return cls(raw, tuple(sync.get("ids") or ()), floor, file_id, fingerprint, sync.get("backup_day") or "")

    def state(self) -> dict[str, Any]:
        state = json.loads(self.raw)
        for key in ("sync", "drive_meta"):
            state.pop(key, None)
        return state

    def folder_cache(self) -> dict[str, str]:
        return (json.loads(self.raw).get("drive_meta") or {}).get("folder_cache") or {}

    def covers(self, event_id: str, seq: int) -> bool:
        return seq <= self.floor or event_id in self.ids



def make_snapshot(state: dict[str, Any], ids: list[str], backup_day: str = "", drive_meta: dict[str, Any] | None = None) -> Snapshot:
    last = int(state["last_event_seq"])
    document = {**state, "snapshot_event_seq": last, "sync": {"at_seq": last, "ids": ids, "backup_day": backup_day}}
    if drive_meta:
        document["drive_meta"] = drive_meta
    raw = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode()
    return Snapshot(raw, tuple(ids), backup_day=backup_day)
