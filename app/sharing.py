"""Who may look at whose workspace. Off for everybody until an owner turns it on.

While it is on, the owner's Google access is stored here, encrypted, so that viewers can be shown the
owner's data. Turning it off deletes the stored access. The list lives in the operator's Drive, or on this
computer when no such Drive is configured.
"""
from __future__ import annotations

import contextlib
import copy
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import config
from .clock import utc_now_iso
from .domain.values import clean_name
from .errors import AccessDenied, AppError, InvalidInput, SignInRequired, StoreUnavailable
from .gdrive_client import GoogleDriveClient
from .security import USER_DRIVE, User, decrypt, encrypt
from .store.local import write_atomic

log = logging.getLogger(__name__)

FOLDER, FILE_NAME = "_system", "sharing.json"
CACHE_SEC = 20  # how long a change may take to reach the other servers
_EMAIL = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")
_SETUP_NEEDED = (
    "Sharing is not available, because the app's own Google Drive access has expired. "
    "Whoever runs the app has to run scripts/setup_gdrive_oauth.py and update GDRIVE_REFRESH_TOKEN."
)

Owners = dict[str, dict[str, Any]]


@dataclass(frozen=True)
class Access:
    owner_id: str
    owner_email: str
    display_name: str
    business_name: str
    drive_mode: str
    root_folder_name: str
    refresh_token: str


def normalize_email(value: str) -> str:
    return re.sub(r"\s+", "", value or "").lower()


def _read_emails(values: list[str], owner_email: str) -> list[str]:
    emails = []
    for value in values:
        email = normalize_email(value)
        if not email:
            continue
        if not _EMAIL.fullmatch(email):
            raise InvalidInput(f"'{value.strip()[:60]}' is not an email address.")
        if email != owner_email and email not in emails:
            emails.append(email)
    return emails


@contextlib.contextmanager
def _operator_problems():
    """The operator's Drive access has nothing to do with the user's own sign-in."""
    try:
        yield
    except SignInRequired as exc:
        raise StoreUnavailable(_SETUP_NEEDED, code="sharing_unavailable") from exc


class SharingRegistry:
    def __init__(self, drive: GoogleDriveClient | None) -> None:
        self._drive = drive
        self._lock = threading.RLock()
        self._owners: Owners = {}
        self._file_id = ""
        self._read_at = float("-inf")

    @property
    def _path(self):
        return config.APP_CACHE_DIR / "sharing_cache.json"

    # ---------- Storage ----------

    def _read(self, file_id: str = "") -> Owners:
        """The current list. Raises StoreUnavailable instead of pretending that nothing is shared."""
        try:
            if self._drive is None:
                raw = self._path.read_bytes() if self._path.exists() else b""
            else:
                self._file_id = file_id or (self._drive.find_file(FILE_NAME, FOLDER) or {}).get("id", "")
                raw = self._drive.download_bytes(self._file_id) if self._file_id else b""
            owners = json.loads(raw)["owners"] if raw else {}
        except (ValueError, KeyError, TypeError, OSError) as exc:
            log.exception("The list of shared workspaces cannot be read")
            raise StoreUnavailable("The list of shared workspaces cannot be read.", code="sharing_unavailable") from exc
        self._owners, self._read_at = owners, time.monotonic()
        return owners

    def _write(self, owners: Owners) -> str:
        """Returns the id of the file, or "" when another server has just created the list as well."""
        raw = json.dumps({"owners": owners}, ensure_ascii=False).encode()
        if self._drive is None:
            write_atomic(self._path, raw)
            return ""
        file = self._drive.upload_bytes(FILE_NAME, FOLDER, raw, "application/json", overwrite=True, file_id=self._file_id)
        if not self._file_id:
            oldest = self._drive.find_file(FILE_NAME, FOLDER)
            if oldest and oldest["id"] != file["id"]:
                self._drive.delete_file(file["id"])
                return ""
        return file["id"]

    def _current(self) -> Owners:
        with self._lock, _operator_problems():
            return self._owners if time.monotonic() - self._read_at < CACHE_SEC else self._read()

    def _change(self, owner_id: str, build: Callable[[dict[str, Any]], dict[str, Any] | None]) -> None:
        """Replace one owner's entry, based on the latest list, and make sure that it stayed there.

        Another server may write the same file at the same moment; whoever finds their entry missing
        afterwards writes it again.
        """
        with self._lock, _operator_problems():
            for _ in range(3):
                owners = copy.deepcopy(self._read())
                entry = build(owners.get(owner_id) or {})
                if entry is None or owners.get(owner_id) == entry:
                    return
                file_id = self._write({**owners, owner_id: entry})
                if self._read(file_id).get(owner_id) == entry:
                    return
        raise StoreUnavailable("Your choice could not be saved. Try again in a moment.")

    # ---------- For the owner ----------

    def settings_of(self, user: User) -> dict[str, Any]:
        entry, problem = {}, ""
        try:
            entry = self._current().get(user.owner_id) or {}
        except AppError as exc:
            problem = str(exc)
        return {
            "business_name": entry.get("business_name") or "",
            "visible": bool(entry.get("visible")),
            "allowed_emails": list(entry.get("allowed_emails") or []),
            "updated_at": entry.get("updated_at") or "",
            "registry_ok": not problem,
            "registry_error": problem,
        }

    def update(self, user: User, business_name: str, visible: bool, allowed_emails: list[str]) -> dict[str, Any]:
        emails = _read_emails(allowed_emails, user.email)
        if visible and user.drive_mode == USER_DRIVE and not user.refresh_token:
            raise SignInRequired("Your Google sign-in has expired. Please sign in again.")
        entry = {
            "owner_id": user.owner_id,
            "owner_email": user.email,
            "display_name": user.name,
            "business_name": clean_name(business_name) or user.name,
            "visible": visible,
            "allowed_emails": emails,
            "drive_mode": user.drive_mode,
            "root_folder_name": config.GDRIVE_ROOT_FOLDER_NAME,
            "enc_refresh_token": encrypt(user.refresh_token) if visible and user.drive_mode == USER_DRIVE else "",
            "updated_at": utc_now_iso(),
        }
        self._change(user.owner_id, lambda _old: entry)
        return self.settings_of(user)

    def refresh_token_of(self, user: User) -> None:
        """Keep the access that viewers use valid when the owner signs in again."""
        def build(old: dict[str, Any]) -> dict[str, Any] | None:
            if not old.get("visible") or old.get("drive_mode") != USER_DRIVE:
                return None
            return {**old, "enc_refresh_token": encrypt(user.refresh_token), "updated_at": utc_now_iso()}

        if (self._current().get(user.owner_id) or {}).get("visible"):
            self._change(user.owner_id, build)

    # ---------- For viewers ----------

    @staticmethod
    def _may_view(entry: dict[str, Any], email: str) -> bool:
        return bool(email and entry.get("visible") and email in map(normalize_email, entry.get("allowed_emails") or []))

    def shared_with(self, email: str) -> list[dict[str, Any]]:
        entries = [entry for entry in self._current().values() if self._may_view(entry, normalize_email(email))]
        return sorted(
            ({key: entry.get(key) or "" for key in ("owner_id", "owner_email", "display_name", "business_name", "updated_at")} for entry in entries),
            key=lambda entry: (entry["business_name"] or entry["display_name"]).lower(),
        )

    def access(self, owner_id: str, email: str) -> Access:
        """What is needed to open the owner's workspace, if the owner allows this viewer to see it."""
        entry = self._current().get(owner_id) or {}
        if not self._may_view(entry, normalize_email(email)):
            raise AccessDenied("This workspace is not shared with you.", code="not_shared")
        return Access(
            owner_id=owner_id,
            owner_email=entry.get("owner_email") or "",
            display_name=entry.get("display_name") or "",
            business_name=entry.get("business_name") or "",
            drive_mode=entry.get("drive_mode") or USER_DRIVE,
            root_folder_name=entry.get("root_folder_name") or config.GDRIVE_ROOT_FOLDER_NAME,
            refresh_token=decrypt(entry.get("enc_refresh_token") or ""),
        )
