"""One workspace's folder on this computer: state copy, event journal, upload queue and file cache."""
from __future__ import annotations

import contextlib
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any

from ..errors import InvalidInput, StoreUnavailable
from .eventlog import Entry, Snapshot, parse_file_name

log = logging.getLogger(__name__)


def write_atomic(path: Path, data: bytes) -> None:
    """Replace a file completely or not at all, even if the power fails halfway."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(6):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:  # OneDrive or a virus scanner has the file open for a moment
                if attempt == 5:
                    raise
                time.sleep(0.05 * 2**attempt)
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)


class LocalDisk:
    def __init__(self, root: Path) -> None:
        self.root = root = Path(os.path.abspath(root))
        self._journal = root / "events_pending"
        self._state = root / "state_cache.json"
        self._previous = root / "state_cache.bak.json"
        self._queue = root / "pending_uploads.json"

    # ---------- State ----------

    def load_snapshot(self) -> Snapshot | None:
        """The last saved state, or the one before it if the file is damaged. None when there is none."""
        damaged = False
        for path in (self._state, self._previous):
            try:
                return Snapshot.parse(path.read_bytes())
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as exc:
                log.error("Cannot read %s: %s", path, exc)
                damaged = True
        if damaged:
            raise StoreUnavailable(
                f"The data file {self._state} is damaged and has no usable copy. "
                "Restore it from a backup, or delete it to start with an empty workspace."
            )
        return None

    def save_snapshot(self, raw: bytes) -> None:
        with _disk_errors():
            if self._state.exists():
                write_atomic(self._previous, self._state.read_bytes())
            write_atomic(self._state, raw)

    # ---------- Journal of events that are not stored anywhere else yet ----------

    def journal(self) -> dict[str, Entry]:
        entries = {}
        for path in sorted(self._journal.glob("*.json")):
            parsed = parse_file_name(path.name)
            if parsed is None:
                continue
            try:
                raw = path.read_bytes()
                json.loads(raw)
            except (OSError, ValueError) as exc:
                log.error("Skipping unreadable journal file %s: %s", path, exc)
                continue
            seq, event_id = parsed
            entries[event_id] = Entry(event_id, seq, raw)
        return entries

    def add_event(self, entry: Entry) -> None:
        with _disk_errors():
            write_atomic(self._journal / entry.file_name, entry.raw)

    def remove_events(self, event_ids: set[str]) -> None:
        for path in self._journal.glob("*.json"):
            parsed = parse_file_name(path.name)
            if parsed and parsed[1] in event_ids:
                with contextlib.suppress(OSError):
                    path.unlink()

    # ---------- Files waiting to be copied to Drive ----------

    def load_queue(self) -> list[dict[str, Any]]:
        try:
            return json.loads(self._queue.read_bytes())
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            log.error("Upload queue %s is unreadable: %s", self._queue, exc)
            return []

    def save_queue(self, queue: list[dict[str, Any]]) -> None:
        with _disk_errors():
            write_atomic(self._queue, json.dumps(queue).encode())

    # ---------- Photos and PDFs ----------

    def file_path(self, relative: str) -> Path:
        """Path of a stored file; refuses anything that would leave the workspace folder."""
        # Not Path.resolve(): on Windows its result varies while another thread is creating the folder.
        path = Path(os.path.normpath(self.root / relative))
        if self.root not in path.parents:
            raise InvalidInput("Invalid file path.")
        return path

    def delete_old_files(self, folder: str, days: float, keep: set[str]) -> None:
        limit = time.time() - days * 86400
        for path in self.file_path(folder).glob("*"):
            with contextlib.suppress(OSError):
                if path.is_file() and path.name not in keep and path.stat().st_mtime < limit:
                    path.unlink()

    def write_file(self, relative: str, content: bytes) -> Path:
        path = self.file_path(relative)
        with _disk_errors():
            write_atomic(path, content)
        return path


@contextlib.contextmanager
def _disk_errors():
    try:
        yield
    except OSError as exc:
        log.exception("Local disk write failed")
        raise StoreUnavailable(f"Could not write to disk ({exc.strerror or exc}). Nothing was saved.") from exc
