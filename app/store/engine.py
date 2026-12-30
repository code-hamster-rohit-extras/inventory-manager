"""The engine under the store: one workspace in memory, backed by an event log.

Every change is one small JSON event. The workspace is the snapshot (state.json) plus all events that
are not part of it yet, replayed in a fixed order. Events are only ever added, so two servers saving at
the same moment cannot overwrite each other; each one picks up the other's events and gets the same
result (see merge.py).

Three ways of running:
* write-through (serverless): a change is confirmed once its event is stored in Google Drive;
* journal (own computer with Drive): confirmed once it is on disk, a background thread copies it to Drive;
* local only: like journal, without Drive.

``_io_lock`` lets one thread at a time talk to Drive. ``_lock`` protects the data in memory and is never
held during network calls, so reading stays fast while something is being saved.
"""
from __future__ import annotations

import contextlib
import itertools
import json
import logging
import mimetypes
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import clock, config
from ..config import (
    COMPACT_EVERY_N_EVENTS,
    REMOTE_CHECK_INTERVAL_SEC,
    SYNC_INTERVAL_SEC,
    SYNC_WRITE_THROUGH,
)
from ..errors import AppError, Conflict, StoreUnavailable
from ..gdrive_client import DriveFileMissing, GoogleDriveClient
from .eventlog import Entry, Snapshot, make_snapshot
from .events import apply_event, find_request
from .ids import new_id
from .local import LocalDisk
from .remote import STAGING_DAYS, DriveLog, Listing, drive_time, fingerprint
from .state import State, empty_state, load_state

log = logging.getLogger(__name__)

EVENT_IDS_TO_KEEP = 1000
LOCAL_SNAPSHOT_EVERY = 20
BYTES_PER_COMPACTION_EVENT = 400_000  # large workspaces rewrite their snapshot less often
_MAX_RETRY_DELAY = 60.0


@dataclass
class Change:
    """What a user action wants to record. ``ref`` identifies the result (a bill id, a document id...)."""

    payload: dict[str, Any]
    ref: Any = None


@dataclass
class FileCopy:
    """A photo or PDF: where it is kept on this computer and in Drive."""

    local: str
    folder: str
    name: str
    content: bytes = field(repr=False)
    mime: str = ""
    overwrite: bool = False


class _UnusableEvent(Exception):
    def __init__(self, event_id: str) -> None:
        super().__init__(event_id)
        self.event_id = event_id


class StoreEngine:
    LOCAL_STAGING = "uploads/_staging"

    def __init__(
        self,
        tenant_id: str = "default",
        drive_client: GoogleDriveClient | None = None,
        start_worker: bool = True,
        write_through: bool | None = None,
        cache_base_dir: Path | None = None,
        business_name: str = "",
    ) -> None:
        self.tenant_id = tenant_id or "default"
        self.drive = drive_client
        self.write_through = drive_client is not None and (SYNC_WRITE_THROUGH if write_through is None else write_through)
        self.disk = LocalDisk(cache_base_dir or config.APP_CACHE_DIR / "tenants" / self.tenant_id)
        prefix = "" if self.tenant_id == "default" else f"tenants/{self.tenant_id}"
        self._remote = DriveLog(drive_client, prefix) if drive_client is not None else None
        self._business_name = business_name

        self._io_lock = threading.RLock()
        self._lock = threading.RLock()
        self._files_lock = threading.Lock()

        self._state: State = empty_state(business_name)  # never served before _loaded is set
        self._loaded = False
        self._snapshot = Snapshot()
        self._entries: dict[str, Entry] = {}  # events after the snapshot that are safely stored
        self._pending: dict[str, Entry] = {}  # events that exist on this computer only
        self._unusable: set[str] = set()
        self._tail: tuple[int, str, str] = (0, "", "")
        self._last_event_id = ""
        self._saved_event_id = ""  # last event in the copy on this computer
        self._unknown_events: set[str] = set()  # asked for by a browser, but not to be found anywhere
        self._listing = Listing(None, ())

        self._checked_at = 0.0
        self._last_sync_at = ""
        self._last_error = ""
        self._syncing = False

        self._uploads: list[dict[str, Any]] = []
        self._use_worker = start_worker and drive_client is not None and not self.write_through
        self._worker: threading.Thread | None = None
        self._wake = threading.Event()
        self._stop = threading.Event()

    # ---------- Opening ----------

    def ensure_ready(self, check_remote: bool = False, min_event: str = "") -> None:
        """Load the workspace on first use, and pick up changes made elsewhere when it is time to.

        ``min_event`` is the last event the user's browser has seen. If this server does not know it
        yet, it catches up first, so that nobody saves something and then does not find it.
        """
        if not self._loaded:
            with self._io_lock:
                if not self._loaded:
                    self._load()
        if not self.write_through:
            return
        behind = bool(min_event) and min_event not in self._unknown_events and not self.has_event(min_event)
        if behind or (check_remote and abs(time.time() - self._checked_at) > REMOTE_CHECK_INTERVAL_SEC):
            self._catch_up(wait=behind, wanted_event=min_event if behind else "")

    def _load(self) -> None:
        self._uploads = self.disk.load_queue()
        if not self.write_through:
            self._pending = self.disk.journal()
        try:
            if self._remote is None:
                self._load_from_disk()
            else:
                self._remote.open()
                self._refresh()
        except StoreUnavailable as exc:
            # Never continue with an empty workspace: the user would believe that everything is gone.
            if self._remote is None or self.write_through or not self._load_from_disk(required=False):
                raise
            log.warning("Google Drive cannot be reached; working from the copy on this computer: %s", exc)
            self._last_error = str(exc)
        self._loaded = True
        self.disk.delete_old_files(self.LOCAL_STAGING, STAGING_DAYS, keep=self._staging_tokens())
        if self._use_worker and self._worker is None:
            self._stop.clear()
            self._worker = threading.Thread(target=self._work, name=f"drive-sync-{self.tenant_id}", daemon=True)
            self._worker.start()

    def _load_from_disk(self, required: bool = True) -> bool:
        snapshot = self.disk.load_snapshot()
        if snapshot is None and not required:
            return False
        snapshot = snapshot or Snapshot()
        if self._remote is None:
            self._pending = {key: entry for key, entry in self._pending.items() if not snapshot.covers(key, entry.seq)}
        self._rebuild(snapshot, {})
        self._saved_event_id = self._last_event_id
        return True

    def shutdown(self) -> None:
        """Stop the background thread after a last attempt to copy everything to Drive."""
        self._stop.set()
        self._wake.set()
        if self._worker and self._worker.is_alive():
            self._worker.join(timeout=10)
        self._worker = None
        if self._loaded and not self.write_through:
            with contextlib.suppress(AppError):
                if self._remote is not None:
                    self.sync_now()
            with contextlib.suppress(AppError):
                self._save_to_disk()

    def _staging_tokens(self) -> set[str]:
        with self._lock:
            return {image["staging_token"] for image in self._state["source_document_images"].values() if image.get("staging_token")}

    # ---------- Replaying ----------

    def _rebuild(self, snapshot: Snapshot, entries: dict[str, Entry]) -> None:
        """Work out the state from scratch: snapshot, then stored events, then events only we know."""
        with self._lock:
            # A pending event with a number the snapshot includes was not necessarily part of it.
            on_disk_only = snapshot.file_id == ""
            pending = [
                entry for entry in sorted(self._pending.values(), key=lambda entry: entry.order)
                if entry.event_id not in entries and entry.event_id not in snapshot.ids
                and not (on_disk_only and entry.seq <= snapshot.floor)
            ]
            while True:
                try:
                    state = load_state(snapshot.state(), self._business_name) if snapshot.raw else empty_state(self._business_name)
                    stored = sorted((e for e in entries.values() if e.event_id not in self._unusable), key=lambda entry: entry.order)
                    for entry in stored:
                        self._apply(state, entry)
                    tail = stored[-1].order if stored else (int(state["last_event_seq"]), "", "")
                    renumbered = []
                    for entry in pending:
                        if entry.event_id not in self._unusable:
                            entry = replace(entry, seq=int(state["last_event_seq"]) + 1)
                            self._apply(state, entry)
                            renumbered.append(entry)
                    break
                except _UnusableEvent as exc:
                    self._unusable.add(exc.event_id)
            self._state, self._snapshot, self._entries, self._tail = state, snapshot, dict(entries), tail
            self._pending.update({entry.event_id: entry for entry in renumbered})
            if renumbered or stored:
                self._last_event_id = (renumbered or stored)[-1].event_id
            elif snapshot.ids:
                self._last_event_id = snapshot.ids[-1]

    @staticmethod
    def _apply(state: State, entry: Entry) -> None:
        try:
            apply_event(state, entry.event())
        except Exception as exc:
            log.exception("Event %s cannot be applied and is left out", entry.file_name)
            raise _UnusableEvent(entry.event_id) from exc

    def has_event(self, event_id: str) -> bool:
        with self._lock:
            return event_id in self._entries or event_id in self._pending or event_id in self._snapshot.ids

    @property
    def last_event_id(self) -> str:
        return self._last_event_id

    @property
    def last_seq(self) -> int:
        return int(self._state["last_event_seq"])

    # ---------- Reading from Drive ----------

    def _refresh(self) -> None:
        """Bring in everything that other servers have written. The caller holds the io lock."""
        for attempt in range(5):
            listing = self._remote.scan()
            if attempt < 2 and self._has_gap(listing):
                time.sleep(0.3)  # Drive has not listed an event yet that somebody already built upon
                continue
            try:
                self._absorb(listing)
                break
            except DriveFileMissing:  # tidied up by another server between listing and reading
                time.sleep(0.2)
            except StoreUnavailable as exc:
                if exc.code == "folder_gone":
                    self._loaded = False  # look for the folder again next time
                raise
        else:
            raise StoreUnavailable("Google Drive is changing too quickly to be read. Try again in a moment.")
        self._checked_at = time.time()
        self._last_sync_at = clock.utc_now_iso()
        self._last_error = ""

    def _has_gap(self, listing: Listing) -> bool:
        numbers = {seq for event_id, seq, _ in listing.files if not self.has_event(event_id) and seq > self.last_seq}
        return self._loaded and bool(numbers) and len(numbers) < max(numbers) - self.last_seq

    def _absorb(self, listing: Listing) -> None:
        snapshot = self._snapshot
        lost = listing.snapshot is None and bool(snapshot.file_id)
        if lost:
            self._remote.check_folders()  # tells the user if the whole folder is gone
            log.error("state.json disappeared from Google Drive; writing it again")
            snapshot = replace(snapshot, file_id="", fingerprint="")
        elif listing.snapshot is None:
            if not self._loaded and (backup := self._remote.newest_backup()):
                log.error("state.json is missing in Google Drive; continuing from the newest backup")
                snapshot = backup
        elif fingerprint(listing.snapshot) != snapshot.fingerprint:
            snapshot = self._remote.read_snapshot(listing.snapshot)
            self.drive.seed_folder_cache(snapshot.folder_cache())

        with self._lock:
            known = {event_id: entry for event_id, entry in self._entries.items() if not snapshot.covers(event_id, entry.seq)}
        listed = {event_id for event_id, _, _ in listing.files}
        if known and not listed & known.keys() and all(self._is_old(entry) for entry in known.values()):
            self._remote.check_folders()
        fresh, unusable = self._remote.read_events(
            row for row in listing.files
            if row[0] not in known and row[0] not in self._unusable and not snapshot.covers(row[0], row[1])
        )
        with self._lock:
            self._unusable.update(unusable)
            confirmed = {event_id for event_id in self._pending if event_id in listed or event_id in snapshot.ids}
            for event_id in confirmed:
                del self._pending[event_id]
            in_order = all(entry.order > self._tail for entry in fresh)
            if self._loaded and snapshot is self._snapshot and in_order and not self._pending and not confirmed:
                for entry in fresh:
                    self._append(entry)
            elif not self._loaded or fresh or snapshot is not self._snapshot:
                self._rebuild(snapshot, {**known, **{entry.event_id: entry for entry in fresh}})
            self._listing = listing
        if confirmed:
            self.disk.remove_events(confirmed)
        if lost:
            self._compact()

    @staticmethod
    def _is_old(entry: Entry) -> bool:
        return (datetime.now(clock.BUSINESS_TZ) - drive_time(entry.created)).total_seconds() > 120

    def _append(self, entry: Entry) -> None:
        """Apply one more event at the end of the current state."""
        with self._lock:
            entries = self._pending if not entry.created else self._entries
            entries[entry.event_id] = entry
            try:
                self._apply(self._state, entry)
            except _UnusableEvent:
                self._unusable.add(entry.event_id)
                self._rebuild(self._snapshot, self._entries)  # the failed attempt may have changed half of it
                return
            if entry.created:
                self._tail = entry.order
            self._last_event_id = entry.event_id

    def _catch_up(self, wait: bool, wanted_event: str = "") -> None:
        """Refresh for a reader. Without ``wait`` it is skipped while another thread is already busy."""
        if not self._io_lock.acquire(blocking=wait):
            return
        try:
            self._refresh()
            if wanted_event and not self.has_event(wanted_event):
                time.sleep(0.4)
                self._refresh()
                if not self.has_event(wanted_event):
                    self._unknown_events.add(wanted_event)
        except AppError as exc:
            if exc.status == 401 or exc.code == "folder_gone":
                raise
            self._last_error = str(exc)  # keep showing what we have
            self._checked_at = time.time()
            log.warning("Could not check Google Drive for changes: %s", exc)
        finally:
            self._io_lock.release()

    # ---------- Writing ----------

    def commit(
        self,
        kind: str,
        build: Callable[[State, Iterator[int]], Change | None],
        *,
        request_id: str = "",
        settle: bool = True,
    ) -> Any:
        """Record one change and return its ``ref``.

        ``build`` checks the request against the current state (raising InvalidInput) and describes the
        change; None means there is nothing to do. A repeated ``request_id`` returns the first result
        instead of saving twice. ``settle`` looks for simultaneous changes before answering, so that the
        user sees the final document number, or hears that somebody else was faster.
        """
        self.ensure_ready()
        key = f"{kind}:{request_id}" if request_id else ""
        with self._io_lock if self.write_through else contextlib.nullcontext():
            if self.write_through:
                self._refresh()
            with self._lock:
                if key and (done := find_request(self._state, key)):
                    return done["ref"]
                uid = new_id()
                change = build(self._state, itertools.count(uid))
                if change is None:
                    return None
                entry = self._new_entry(kind, change, uid, key)
                if not self.write_through:
                    self.disk.add_event(entry)
                    self._append(entry)
            if self.write_through:
                self._append(self._store(entry))
                if settle:
                    self._settle()
                self._compact_if_due()
        if not self.write_through:
            self._wake.set()
            if self._remote is None and len(self._pending) >= LOCAL_SNAPSHOT_EVERY:
                self._save_to_disk()
        return self._outcome(entry, change, key)

    def _new_entry(self, kind: str, change: Change, uid: int, key: str) -> Entry:
        event = {
            "schema_version": 2,
            "seq": self.last_seq + 1,
            "event_id": uuid.uuid4().hex[:12],
            "uid": uid,
            "type": kind,
            "timestamp": clock.utc_now_iso(),
            "payload": change.payload,
            "ref": change.ref,
        }
        if key:
            event["request_id"] = key
        raw = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode()
        return Entry(event["event_id"], event["seq"], raw)

    def _store(self, entry: Entry) -> Entry:
        try:
            stored = self._remote.append(entry)
        except AppError:
            raise
        except Exception as exc:
            log.exception("Saving to Google Drive failed")
            raise StoreUnavailable("Google Drive did not confirm the save. Check your connection and try again.") from exc
        return replace(stored, created=stored.created or clock.utc_now_iso())

    def _settle(self) -> None:
        try:
            self._refresh()
        except AppError as exc:  # the change itself is stored
            log.warning("Could not check for simultaneous changes: %s", exc)

    def _outcome(self, entry: Entry, change: Change, key: str) -> Any:
        with self._lock:
            if key and (done := find_request(self._state, key)):
                return done["ref"]
            left_out = any(dropped["event_id"] == entry.event_id for dropped in self._state["dropped_events"])
        if entry.event_id in self._unusable:
            raise StoreUnavailable("This change could not be saved because of an internal error.")
        if left_out:
            raise Conflict("Somebody else changed this at the same moment, so your change was not applied. Check it and try again.")
        return change.ref

    # ---------- Snapshots ----------

    def _make_snapshot(self, **details: Any) -> Snapshot:
        """The current state, together with the ids of the events that are part of it."""
        with self._lock:
            still_listed = [
                event_id for event_id, seq, _ in self._listing.files
                if self._snapshot.covers(event_id, seq) and event_id not in self._unusable
            ]
            applied = [*self._snapshot.ids, *self._entries, *self._pending]
            recent = [event_id for event_id in applied if event_id not in self._unusable][-EVENT_IDS_TO_KEEP:]
            return make_snapshot(self._state, list(dict.fromkeys([*still_listed, *recent])), **details)

    def _compact_if_due(self) -> None:
        interval = max(COMPACT_EVERY_N_EVENTS, len(self._snapshot.raw) // BYTES_PER_COMPACTION_EVENT)
        if len(self._entries) < interval:
            return
        try:
            self._compact()
        except AppError as exc:
            log.warning("Could not tidy up the event log: %s", exc)  # events stay, so nothing is lost

    def _compact(self) -> None:
        """Store the current state as the new snapshot and delete events that are no longer needed."""
        today = clock.today().isoformat()
        with self._lock:
            if self._pending:  # an event must have its own file in Drive before a snapshot may contain it
                return
            previous, included = self._snapshot, set(self._entries)
            snapshot = self._make_snapshot(backup_day=today, drive_meta={"folder_cache": self.drive.export_folder_cache()})
        file = self._remote.write_snapshot(snapshot.raw, previous.file_id)
        with self._lock:
            self._snapshot = replace(snapshot, file_id=file["id"], fingerprint=fingerprint(file))
            self._entries = {key: entry for key, entry in self._entries.items() if key not in included}
            self._state["snapshot_event_seq"] = self.last_seq
        now = drive_time(file.get("modifiedTime"))
        self._remote.delete_old_events(self._listing, previous, now)
        if previous.backup_day != today:
            self._remote.write_backup(snapshot.raw, today)
            self._remote.delete_old_staging(now, keep=self._staging_tokens())

    def _save_to_disk(self) -> None:
        """Save the state on this computer.

        Without Drive the journal keeps everything since the previous save, so that the previous copy
        plus the journal can replace a damaged file.
        """
        with self._lock:
            if self._saved_event_id == self._last_event_id:
                return
            snapshot = self._make_snapshot()
            self.disk.save_snapshot(snapshot.raw)
            self._saved_event_id = self._last_event_id
            if self._remote is None:
                previous, self._snapshot, self._pending = self._snapshot, snapshot, {}
                self.disk.remove_events(set(previous.ids))

    # ---------- Background copy to Drive (own computer) ----------

    def _work(self) -> None:
        delay = 0.0
        while not self._stop.is_set():
            self._wake.wait(SYNC_INTERVAL_SEC)
            self._wake.clear()
            if self._stop.wait(delay):
                return
            due = abs(time.time() - self._checked_at) > REMOTE_CHECK_INTERVAL_SEC
            if not (self._pending or self._uploads or due):
                continue
            try:
                self.sync_now()
                delay = 0.0
            except AppError as exc:
                delay = min(max(delay * 2, 2.0), _MAX_RETRY_DELAY)
                log.warning("Copying to Google Drive failed, next try in %.0f s: %s", delay, exc)
            except Exception:
                delay = _MAX_RETRY_DELAY
                log.exception("Copying to Google Drive failed")

    def sync_now(self, compact: bool = False) -> None:
        """Exchange changes with Drive now: read theirs, send ours."""
        self.ensure_ready()
        if self._remote is None:
            return
        self._syncing = True
        try:
            with self._io_lock:
                self._refresh()
                for entry in sorted(self._pending.values(), key=lambda entry: entry.order):
                    stored = self._store(entry)
                    with self._lock:
                        self._pending.pop(entry.event_id, None)
                        self._entries[entry.event_id] = stored
                        self._tail = max(self._tail, stored.order)
                    self.disk.remove_events({entry.event_id})
                if compact and self._entries:
                    self._compact()
                elif not self._pending:
                    self._compact_if_due()
            self._send_files()
            if not self.write_through:
                self._save_to_disk()
        except AppError as exc:
            self._last_error = str(exc)
            raise
        finally:
            self._syncing = False

    # ---------- Photos and PDFs ----------

    def store_files(self, files: list[FileCopy]) -> list[str]:
        """Keep files on this computer and in Drive. Returns the names that could not be stored in Drive.

        The records they belong to are already saved, so a failed copy is reported, not raised.
        """
        for file in files:
            with contextlib.suppress(StoreUnavailable):
                self.disk.write_file(file.local, file.content)
        if self._remote is None:
            return []
        if not self.write_through:
            with self._files_lock:
                for file in files:
                    row = {
                        "local_path": str(self.disk.file_path(file.local)), "remote_folder": self._remote.path(file.folder),
                        "remote_name": file.name, "mime_type": file.mime or guess_mime(file.name), "overwrite": file.overwrite,
                    }
                    self._uploads = [other for other in self._uploads if _target(other) != _target(row)] + [row]
                self.disk.save_queue(self._uploads)
            self._wake.set()
            return []

        def send(file: FileCopy) -> str:
            try:
                self.drive.upload_bytes(
                    file.name, self._remote.path(file.folder), file.content, file.mime or guess_mime(file.name), overwrite=file.overwrite,
                )
                return ""
            except Exception as exc:
                log.warning("Could not store %s in Google Drive: %s", file.name, exc)
                return file.name

        with ThreadPoolExecutor(max_workers=4) as pool:
            return [name for name in pool.map(send, files) if name]

    def _send_files(self) -> None:
        """Work through the upload queue."""
        with self._files_lock:
            queue = list(self._uploads)
        for row in queue:
            path = Path(row["local_path"])
            if path.exists():
                self.drive.upload_bytes(
                    row["remote_name"], row["remote_folder"], path.read_bytes(), row["mime_type"], overwrite=bool(row.get("overwrite")),
                )
            else:
                log.warning("File %s disappeared before it was copied to Google Drive", path)
            with self._files_lock:
                self._uploads = [other for other in self._uploads if other != row]
                self.disk.save_queue(self._uploads)

    def fetch_file(self, local: str, folder: str, name: str) -> Path | None:
        """Path of a stored file, downloading it from Drive if this computer does not have it."""
        path = self.disk.file_path(local)
        if path.is_file():
            return path
        if self._remote is None:
            return None
        file = self.drive.find_file(name, self._remote.path(folder))
        return self.disk.write_file(local, self.drive.download_bytes(file["id"])) if file else None

    # ---------- Status ----------

    def get_sync_status(self) -> dict[str, Any]:
        with self._lock:
            pending, files = len(self._pending) if self._remote else 0, len(self._uploads)
            unusable, dropped = len(self._unusable), list(self._state["dropped_events"])
        if self._remote is None:
            status = "local_only"
        elif self._last_error:
            status = "error"
        elif self._syncing:
            status = "syncing"
        else:
            status = "pending" if pending or files else "synced"
        return {
            "status": status,
            "mode": "gdrive" if self._remote else "local_temp",
            "gdrive_connected": self._remote is not None,
            "tenant_id": self.tenant_id,
            "pending_events": pending,
            "pending_files": files,
            "last_event_seq": self.last_seq,
            "last_event_id": self._last_event_id,
            "snapshot_event_seq": int(self._state.get("snapshot_event_seq") or 0),
            "last_sync_at": self._last_sync_at,
            "last_error": self._last_error,
            "unusable_events": unusable,
            "dropped_events": dropped[-10:],
        }


def guess_mime(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _target(row: dict[str, Any]) -> tuple[str, str]:
    return row["remote_folder"], row["remote_name"]
