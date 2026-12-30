"""Small Google Drive v3 client (drive.file scope: it only ever sees files that this app created)."""
from __future__ import annotations

import contextlib
import json
import logging
import random
import threading
import time
import uuid
from typing import Any

import requests
from requests.adapters import HTTPAdapter

from .errors import SignInRequired, StoreUnavailable

log = logging.getLogger(__name__)

FILES_URL = "https://www.googleapis.com/drive/v3/files"
UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"
TOKEN_URL = "https://oauth2.googleapis.com/token"
FOLDER_MIME = "application/vnd.google-apps.folder"

_FILE_FIELDS = "id,name,createdTime,modifiedTime,size,md5Checksum,parents,trashed"
_CONNECT_TIMEOUT = 6
_ATTEMPTS = 4
_TIME_BUDGET_SEC = 25.0  # a serverless request must be answered within a minute
_BUSY_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "backendError", "internalError"}
_RETRY_DELAY_SEC = 0.4
_CREATE_SETTLE_SEC = 0.7


class DriveError(StoreUnavailable):
    """Drive could not do what was asked; trying again later may help."""


class DriveFileMissing(DriveError):
    """The file or folder does not exist (any more)."""

    code = "drive_file_missing"


class DriveFolderTrashed(DriveError):
    """The folder exists, but in the trash."""

    code = "drive_folder_trashed"


class GoogleDriveClient:
    """Addresses folders by path ("bills/2026-12") and remembers their ids."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        root_folder_id: str = "",
        root_folder_name: str = "inventory-manager",
    ) -> None:
        self.root_folder_name = root_folder_name
        self._client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token
        self._access_token = ""
        self._token_expires_at = 0.0
        self._token_lock = threading.Lock()
        self._configured_root = root_folder_id
        self._root_id = root_folder_id
        self._folder_ids: dict[str, str] = {}
        self._folder_lock = threading.RLock()
        self._session = requests.Session()
        self._session.mount("https://", HTTPAdapter(pool_connections=4, pool_maxsize=16))

    # ---------- Sign-in ----------

    def use_refresh_token(self, refresh_token: str) -> None:
        """Take over the token of a newer sign-in."""
        with self._token_lock:
            if refresh_token and refresh_token != self._refresh_token:
                self._refresh_token, self._access_token = refresh_token, ""

    def _token(self, rejected: str = "") -> str:
        """A valid access token. ``rejected`` is one that Google has just refused."""
        with self._token_lock:
            if self._access_token and self._access_token != rejected and time.time() < self._token_expires_at:
                return self._access_token
            form = {
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "refresh_token": self._refresh_token,
                "grant_type": "refresh_token",
            }
            response = self._send("POST", TOKEN_URL, data=form)
            if response.status_code != 200:
                error = _json(response).get("error")
                log.warning("Google refused to renew the sign-in: %s %s", response.status_code, error)
                if error in ("invalid_grant", "unauthorized_client", "invalid_client"):
                    raise SignInRequired("Your Google sign-in has expired or was revoked. Sign in with Google again.")
                raise DriveError("Google sign-in is not answering at the moment. Try again in a minute.")
            data = _json(response)
            self._access_token = data["access_token"]
            self._token_expires_at = time.time() + float(data.get("expires_in") or 3600) - 90
            return self._access_token

    # ---------- Requests ----------

    def _send(self, method: str, url: str, read_timeout: float = 20, **options: Any) -> requests.Response:
        """One HTTP call, repeated after connection problems and while Google asks for patience."""
        deadline = time.monotonic() + _TIME_BUDGET_SEC
        for attempt in range(1, _ATTEMPTS + 1):
            delay = _RETRY_DELAY_SEC * 2 ** (attempt - 1) * random.uniform(0.8, 1.3)
            try:
                response = self._session.request(method, url, timeout=(_CONNECT_TIMEOUT, read_timeout), **options)
            except requests.RequestException as exc:
                log.warning("Google Drive: %s failed (%s), attempt %d", method, type(exc).__name__, attempt)
                if attempt == _ATTEMPTS or time.monotonic() + delay > deadline:
                    raise DriveError("Google Drive cannot be reached. Check the internet connection and try again.") from exc
            else:
                busy = response.status_code == 429 or response.status_code >= 500 or (
                    response.status_code == 403 and _reason(response) in _BUSY_REASONS
                )
                if not busy or attempt == _ATTEMPTS or time.monotonic() + delay > deadline:
                    return response
                log.warning("Google Drive: %s answered %d, attempt %d", method, response.status_code, attempt)
                retry_after = response.headers.get("Retry-After") or ""
                delay = max(delay, min(float(retry_after), 5.0) if retry_after.isdigit() else 0)
            time.sleep(delay)
        raise AssertionError("unreachable")

    def _call(self, method: str, url: str, *, headers: dict[str, str] | None = None, **options: Any) -> requests.Response:
        token = self._token()
        for renewed in (False, True):
            response = self._send(method, url, headers={**(headers or {}), "Authorization": f"Bearer {token}"}, **options)
            if response.status_code != 401 or renewed:
                break
            token = self._token(rejected=token)
        if response.status_code >= 400:
            raise _explain(method, response)
        return response

    # ---------- Folders ----------

    def seed_folder_cache(self, ids: dict[str, str]) -> None:
        """Folder ids remembered in the snapshot; saves lookups on a cold start."""
        with self._folder_lock:
            for path, folder_id in ids.items():
                self._folder_ids.setdefault(path.strip("/"), folder_id)

    def export_folder_cache(self) -> dict[str, str]:
        """Shared folders only. There is one folder per intake below them, which would add up."""
        with self._folder_lock:
            shared = sorted((path for path in self._folder_ids if path.count("/") <= 1), reverse=True)
            return {path: self._folder_ids[path] for path in shared[:60]}

    def _forget(self, path: str) -> None:
        with self._folder_lock:
            for known in [known for known in self._folder_ids if known == path or known.startswith(f"{path}/")]:
                del self._folder_ids[known]

    def open_folders(self, paths: list[str]) -> None:
        """Find or create folders that hold the app's own data.

        Raises DriveFolderTrashed instead of creating an empty folder next to one in the trash.
        """
        if self._root_id and not self._configured_root and not self.folder_exists(""):
            with self._folder_lock:
                self._root_id, self._folder_ids = "", {}
        self._folder_id("", create=True, check_trash=True)
        for path in paths:
            self._forget(path)
            self._folder_id(path, create=True, check_trash=True)

    def folder_exists(self, path: str) -> bool:
        folder_id = self._folder_id(path, create=False)
        if not folder_id:
            return False
        try:
            return not self._call("GET", f"{FILES_URL}/{folder_id}", params={"fields": "id,trashed"}).json().get("trashed")
        except DriveFileMissing:
            return False

    def _folder_id(self, path: str, create: bool, check_trash: bool = False) -> str:
        """Id of a folder given by its path, or "" if it does not exist and may not be created."""
        with self._folder_lock:
            if not self._root_id:
                self._root_id = self._find_folder(self.root_folder_name, "", create, check_trash, shared=True)
            parent, built = self._root_id, ""
            for part in filter(None, path.strip("/").split("/")):
                if not parent:
                    return ""
                built = f"{built}/{part}".lstrip("/")
                if built not in self._folder_ids:
                    # Folders further down have unique names, so nobody else can be creating them.
                    folder_id = self._find_folder(part, parent, create, check_trash, shared=built.count("/") <= 1)
                    if not folder_id:
                        return ""
                    self._folder_ids[built] = folder_id
                parent = self._folder_ids[built]
            return parent

    def _find_folder(self, name: str, parent: str, create: bool, check_trash: bool, shared: bool) -> str:
        if folder_id := self._oldest_folder(name, parent):
            return folder_id
        if check_trash and self._oldest_folder(name, parent, trashed=True):
            raise DriveFolderTrashed(f"The Drive folder '{name}' is in the trash.")
        if not create:
            return ""
        meta = {"name": name, "mimeType": FOLDER_MIME, **({"parents": [parent]} if parent else {})}
        created = self._call("POST", FILES_URL, params={"fields": "id"}, json=meta).json()["id"]
        if not shared:
            return created
        # Another server may have created the same folder at the same moment. Everybody uses the oldest.
        time.sleep(_CREATE_SETTLE_SEC)
        oldest = self._oldest_folder(name, parent) or created
        if oldest != created:
            self.delete_file(created)
        return oldest

    def _oldest_folder(self, name: str, parent: str, trashed: bool = False) -> str:
        query = f"name = '{_quote(name)}' and mimeType = '{FOLDER_MIME}' and trashed = {str(trashed).lower()}"
        if parent:
            query += f" and '{parent}' in parents"
        found = self._query(query, "id,createdTime", order="createdTime")
        found.sort(key=lambda file: (file.get("createdTime") or "", file["id"]))
        return found[0]["id"] if found else ""

    # ---------- Listing ----------

    def _query(self, query: str, fields: str = _FILE_FIELDS, order: str = "") -> list[dict[str, Any]]:
        files: list[dict[str, Any]] = []
        params: dict[str, Any] = {"q": query, "fields": f"nextPageToken,files({fields})", "pageSize": 1000}
        if order:
            params["orderBy"] = order
        while True:
            page = self._call("GET", FILES_URL, params=params).json()
            files += page.get("files", [])
            if not page.get("nextPageToken"):
                return files
            params["pageToken"] = page["nextPageToken"]

    def list_folders_files(self, folders: list[str]) -> dict[str, list[dict[str, Any]]]:
        """Files of several folders with a single request."""
        ids = {folder: self._folder_id(folder, create=True) for folder in folders}
        parents = " or ".join(f"'{folder_id}' in parents" for folder_id in ids.values())
        files = self._query(f"({parents}) and trashed = false and mimeType != '{FOLDER_MIME}'")
        if any("parents" not in file for file in files):
            return {folder: self.list_files(folder) for folder in folders}
        return {folder: [file for file in files if folder_id in file["parents"]] for folder, folder_id in ids.items()}

    def list_files(self, folder: str) -> list[dict[str, Any]]:
        folder_id = self._folder_id(folder, create=False)
        if not folder_id:
            return []
        return self._query(f"'{folder_id}' in parents and trashed = false and mimeType != '{FOLDER_MIME}'")

    def find_file(self, name: str, folder: str) -> dict[str, Any] | None:
        """The oldest file with this name."""
        folder_id = self._folder_id(folder, create=False)
        if not folder_id:
            return None
        found = self._query(f"name = '{_quote(name)}' and '{folder_id}' in parents and trashed = false", order="createdTime")
        return found[0] if found else None

    # ---------- Files ----------

    def upload_bytes(
        self,
        name: str,
        folder: str,
        content: bytes,
        mime_type: str = "application/octet-stream",
        overwrite: bool = False,
        file_id: str = "",
        keep_folder: bool = False,
    ) -> dict[str, Any]:
        """Create a file, or replace its content (``overwrite``; ``file_id`` saves looking it up).

        If the folder has been deleted meanwhile, it is created again, unless ``keep_folder`` is set.
        """
        if overwrite and not file_id and (existing := self.find_file(name, folder)):
            file_id = existing["id"]
        if file_id:
            try:
                return self._send_content("PATCH", f"{UPLOAD_URL}/{file_id}", {"name": name}, content, mime_type)
            except DriveFileMissing:
                log.warning("%s no longer exists in Drive; creating it again", name)
        for last_try in (keep_folder, True):
            try:
                meta = {"name": name, "parents": [self._folder_id(folder, create=True)]}
                file = self._send_content("POST", UPLOAD_URL, meta, content, mime_type)
            except DriveFileMissing:
                if last_try:
                    raise
            else:
                if last_try or not file.get("trashed"):
                    return file
                self.delete_file(file["id"])
            self._forget(folder.strip("/"))
        raise AssertionError("unreachable")

    def _send_content(self, method: str, url: str, meta: dict[str, Any], content: bytes, mime_type: str) -> dict[str, Any]:
        boundary = uuid.uuid4().hex
        head = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
            f"--{boundary}\r\nContent-Type: {mime_type}\r\n\r\n"
        )
        return self._call(
            method, url,
            params={"uploadType": "multipart", "fields": _FILE_FIELDS},
            headers={"Content-Type": f"multipart/related; boundary={boundary}"},
            data=head.encode() + content + f"\r\n--{boundary}--\r\n".encode(),
            read_timeout=40,
        ).json()

    def download_bytes(self, file_id: str) -> bytes:
        return self._call("GET", f"{FILES_URL}/{file_id}", params={"alt": "media"}, read_timeout=40).content

    def move_file(self, file: dict[str, Any], folder: str, name: str) -> None:
        """Move and rename without transferring the content again."""
        params = {"addParents": self._folder_id(folder, create=True), "removeParents": ",".join(file.get("parents") or []), "fields": "id"}
        self._call("PATCH", f"{FILES_URL}/{file['id']}", params=params, json={"name": name})

    def delete_file(self, file_id: str) -> None:
        with contextlib.suppress(DriveFileMissing):
            self._call("DELETE", f"{FILES_URL}/{file_id}")


def _quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _json(response: requests.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _reason(response: requests.Response) -> str:
    error = _json(response).get("error")
    details = error.get("errors") if isinstance(error, dict) else None
    return str(details[0].get("reason") or "") if details else ""


def _explain(method: str, response: requests.Response) -> Exception:
    """An error the user can act on. Google's own wording goes to the log only."""
    status, reason = response.status_code, _reason(response)
    log.warning("Google Drive: %s answered %d %s: %s", method, status, reason, response.text[:300])
    if status == 404:
        return DriveFileMissing("The file was not found in Google Drive.")
    if status == 401:
        return SignInRequired("Your Google sign-in has expired. Sign in with Google again.")
    if reason in ("storageQuotaExceeded", "teamDriveFileLimitExceeded"):
        return DriveError("Your Google Drive is full. Free up some space, then try again.", code="drive_full")
    if reason in ("insufficientPermissions", "insufficientScopes"):
        return SignInRequired(
            "The app has no permission to use your Google Drive. Sign in again and tick the Drive permission.", code="drive_permission",
        )
    if reason == "accessNotConfigured":
        return DriveError("The Google Drive API is not enabled for this app's Google Cloud project.", code="drive_api_disabled")
    if status in (403, 429) or status >= 500:
        return DriveError("Google Drive is busy at the moment. Try again in a minute.")
    return DriveError(f"Google Drive did not accept the request ({status}).")
