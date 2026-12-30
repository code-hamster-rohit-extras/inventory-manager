"""The workspace's files in Google Drive: snapshot, event files, daily backups and staged uploads."""
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from ..config import BACKUPS_TO_KEEP, EVENT_RETENTION_HOURS
from ..errors import StoreUnavailable
from ..gdrive_client import DriveFileMissing, DriveFolderTrashed, GoogleDriveClient
from .eventlog import Entry, Snapshot, parse_file_name

log = logging.getLogger(__name__)

SYSTEM = "_system"
EVENTS = "_system/events"
BACKUPS = "_system/backups"
STAGING = "_system/staging"
SNAPSHOT_NAME = "state.json"
STAGING_DAYS = 3
_PARALLEL = 8

FOLDER_GONE = (
    "The app's folder in your Google Drive was moved to the trash or deleted. "
    "Restore the '{name}' folder from Drive's Trash, then try again. Nothing was changed."
)

FileInfo = dict[str, Any]


@dataclass(frozen=True)
class Listing:
    snapshot: FileInfo | None
    files: tuple[tuple[str, int, FileInfo], ...]  # (event id, seq, file) in replay order


def fingerprint(file: FileInfo) -> str:
    return file.get("md5Checksum") or f"{file.get('modifiedTime')}:{file.get('size')}"


def drive_time(value: str | None) -> datetime:
    try:
        return datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(UTC)


class DriveLog:
    def __init__(self, drive: GoogleDriveClient, prefix: str = "") -> None:
        self.drive = drive
        self._prefix = prefix

    def path(self, folder: str) -> str:
        return f"{self._prefix}/{folder}" if self._prefix else folder

    def open(self) -> None:
        """Find or create the system folders. Never starts afresh next to data that is in the trash."""
        try:
            self.drive.open_folders([self.path(SYSTEM), self.path(EVENTS)])
        except DriveFolderTrashed as exc:
            raise self._folder_gone() from exc

    def _folder_gone(self) -> StoreUnavailable:
        return StoreUnavailable(FOLDER_GONE.format(name=self.drive.root_folder_name), code="folder_gone")

    # ---------- Reading ----------

    def scan(self) -> Listing:
        system, events = self.path(SYSTEM), self.path(EVENTS)
        folders = self.drive.list_folders_files([system, events])
        snapshots = sorted(
            (file for file in folders[system] if file["name"] == SNAPSHOT_NAME),
            key=lambda file: (file.get("createdTime") or "", file["id"]),
        )
        files: dict[str, tuple[str, int, FileInfo]] = {}
        for file in sorted(folders[events], key=lambda file: (file.get("createdTime") or "", file["id"])):
            if parsed := parse_file_name(file["name"]):
                seq, event_id = parsed
                files.setdefault(event_id, (event_id, seq, file))  # a retried upload may have stored it twice
        ordered = sorted(files.values(), key=lambda row: (row[1], row[2].get("createdTime") or "", row[0]))
        return Listing(snapshots[0] if snapshots else None, tuple(ordered))

    def read_snapshot(self, file: FileInfo) -> Snapshot:
        raw = self.drive.download_bytes(file["id"])
        try:
            return Snapshot.parse(raw, file["id"], fingerprint(file))
        except ValueError as exc:
            log.error("state.json is damaged (%s); using the newest backup", exc)
            backup = self.newest_backup()
            if backup is None:
                raise StoreUnavailable("The data file in Google Drive (state.json) is damaged and there is no backup.") from exc
            return replace(backup, file_id=file["id"], fingerprint=fingerprint(file))

    def read_events(self, rows: Iterable[tuple[str, int, FileInfo]]) -> tuple[list[Entry], list[str]]:
        """Download events. The second list holds the ids of files that contain no usable event."""
        def read(row: tuple[str, int, FileInfo]) -> tuple[str, Entry | None]:
            event_id, seq, file = row
            raw = self.drive.download_bytes(file["id"])
            try:
                event = json.loads(raw)
                usable = {"type", "payload", "timestamp"} <= event.keys()
            except (ValueError, AttributeError):
                usable = False
            return event_id, Entry(event_id, seq, raw, file.get("createdTime") or "") if usable else None

        results = _in_parallel(read, list(rows))
        return [entry for _, entry in results if entry], [event_id for event_id, entry in results if entry is None]

    def list_backups(self) -> list[FileInfo]:
        """Newest first."""
        backups = [file for file in self.drive.list_files(self.path(BACKUPS)) if file["name"].startswith("state_")]
        return sorted(backups, key=lambda file: file["name"], reverse=True)

    def read_backup(self, name: str) -> bytes:
        return self.drive.download_bytes(next(file["id"] for file in self.list_backups() if file["name"] == name))

    def newest_backup(self) -> Snapshot | None:
        for file in self.list_backups():
            try:
                return Snapshot.parse(self.drive.download_bytes(file["id"]))
            except (ValueError, DriveFileMissing) as exc:
                log.error("Backup %s cannot be used: %s", file["name"], exc)
        return None

    def check_folders(self) -> None:
        """Called when files that must exist are no longer listed: tell the user if a folder is gone."""
        if not all(self.drive.folder_exists(folder) for folder in ("", self.path(SYSTEM), self.path(EVENTS))):
            raise self._folder_gone()

    # ---------- Writing ----------

    def append(self, entry: Entry) -> Entry:
        try:
            file = self.drive.upload_bytes(entry.file_name, self.path(EVENTS), entry.raw, "application/json", keep_folder=True)
        except DriveFileMissing as exc:
            raise self._folder_gone() from exc
        if file.get("trashed"):  # the folder is in the trash, so nobody would ever see this event
            self.drive.delete_file(file["id"])
            raise self._folder_gone()
        return replace(entry, created=file.get("createdTime") or "")

    def write_snapshot(self, raw: bytes, file_id: str) -> FileInfo:
        file = self.drive.upload_bytes(
            SNAPSHOT_NAME, self.path(SYSTEM), raw, "application/json", overwrite=True, file_id=file_id, keep_folder=True,
        )
        if file.get("trashed"):
            raise self._folder_gone()
        return file

    def write_backup(self, raw: bytes, day: str) -> None:
        folder = self.path(BACKUPS)
        self.drive.upload_bytes(f"state_{day}.json", folder, raw, "application/json", overwrite=True)
        self.delete(self.list_backups()[BACKUPS_TO_KEEP:])

    def delete_old_events(self, listing: Listing, stored_in: Snapshot, now: datetime) -> None:
        """Delete event files that have been part of the snapshot for long enough.

        They are kept for a while because another server may still overwrite the snapshot with a
        slightly older one; the files let everybody notice and catch up.
        """
        limit = now - timedelta(hours=EVENT_RETENTION_HOURS)
        included = set(stored_in.ids)
        self.delete([
            file for event_id, _seq, file in listing.files
            if event_id in included and drive_time(file.get("createdTime")) < limit
        ])

    def delete_old_staging(self, now: datetime, keep: set[str]) -> None:
        """Uploads that were never saved. ``keep`` holds saved ones that could not be moved out yet."""
        limit = now - timedelta(days=STAGING_DAYS)
        staged = self.drive.list_files(self.path(STAGING))
        self.delete([file for file in staged if file["name"] not in keep and drive_time(file.get("createdTime")) < limit])

    def delete(self, files: list[FileInfo]) -> None:
        _in_parallel(lambda file: self.drive.delete_file(file["id"]), files)


def _in_parallel(work: Callable[[Any], Any], jobs: list[Any]) -> list[Any]:
    if len(jobs) <= 1:
        return [work(job) for job in jobs]
    with ThreadPoolExecutor(max_workers=min(_PARALLEL, len(jobs))) as pool:
        return list(pool.map(work, jobs))
