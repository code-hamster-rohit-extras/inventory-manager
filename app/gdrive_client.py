"""Lightweight Google Drive REST API v3 client using OAuth2 refresh token (no bloat)."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import requests

DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"
DRIVE_UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"
OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
FOLDER_MIME = "application/vnd.google-apps.folder"


class GoogleDriveError(RuntimeError):
    pass


class GoogleDriveClient:
    """Thread-safe minimal Drive v3 client scoped strictly to app-created files (`drive.file`)."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        root_folder_id: str = "",
        root_folder_name: str = "InventoryManager",
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.root_folder_id = root_folder_id
        self.root_folder_name = root_folder_name
        self._access_token = ""
        self._token_expiry = 0.0
        self._lock = threading.Lock()
        self._folder_cache: dict[str, str] = {}
        self._session = requests.Session()

    def _get_access_token(self) -> str:
        with self._lock:
            now = time.time()
            if self._access_token and now < self._token_expiry - 60:
                return self._access_token
            resp = self._session.post(
                OAUTH_TOKEN_URL,
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "refresh_token": self.refresh_token,
                    "grant_type": "refresh_token",
                },
                timeout=20,
            )
            if resp.status_code != 200:
                raise GoogleDriveError(f"OAuth token refresh failed ({resp.status_code}): {resp.text[:300]}")
            payload = resp.json()
            self._access_token = payload["access_token"]
            self._token_expiry = now + float(payload.get("expires_in", 3600))
            return self._access_token

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self._get_access_token()}"}
        if extra:
            h.update(extra)
        return h

    def _escape_q(self, val: str) -> str:
        return val.replace("\\", "\\\\").replace("'", "\\'")

    def ensure_root_folder(self) -> str:
        if self.root_folder_id:
            return self.root_folder_id
        q = f"name = '{self._escape_q(self.root_folder_name)}' and mimeType = '{FOLDER_MIME}' and trashed = false"
        resp = self._session.get(
            DRIVE_FILES_URL,
            params={"q": q, "fields": "files(id,name)", "pageSize": 10},
            headers=self._headers(),
            timeout=20,
        )
        if resp.status_code != 200:
            raise GoogleDriveError(f"Drive folder lookup failed ({resp.status_code}): {resp.text[:300]}")
        files = resp.json().get("files", [])
        if files:
            self.root_folder_id = files[0]["id"]
            return self.root_folder_id
        created = self._create_folder(self.root_folder_name, parent_id=None)
        self.root_folder_id = created
        return created

    def _create_folder(self, name: str, parent_id: str | None) -> str:
        meta: dict[str, Any] = {"name": name, "mimeType": FOLDER_MIME}
        if parent_id:
            meta["parents"] = [parent_id]
        resp = self._session.post(
            DRIVE_FILES_URL,
            params={"fields": "id"},
            headers=self._headers({"Content-Type": "application/json"}),
            data=json.dumps(meta),
            timeout=20,
        )
        if resp.status_code not in (200, 201):
            raise GoogleDriveError(f"Drive folder create '{name}' failed ({resp.status_code}): {resp.text[:300]}")
        return resp.json()["id"]

    def ensure_folder_path(self, rel_path: str) -> str:
        """Create/find nested folder path under root (e.g. 'data/events' or 'photos/intake_1')."""
        clean = rel_path.strip("/").replace("\\", "/")
        if not clean:
            return self.ensure_root_folder()
        if clean in self._folder_cache:
            return self._folder_cache[clean]
        parent = self.ensure_root_folder()
        built = ""
        for part in [p for p in clean.split("/") if p]:
            built = f"{built}/{part}" if built else part
            if built in self._folder_cache:
                parent = self._folder_cache[built]
                continue
            q = (
                f"name = '{self._escape_q(part)}' and '{parent}' in parents "
                f"and mimeType = '{FOLDER_MIME}' and trashed = false"
            )
            resp = self._session.get(
                DRIVE_FILES_URL,
                params={"q": q, "fields": "files(id,name)", "pageSize": 5},
                headers=self._headers(),
                timeout=20,
            )
            if resp.status_code != 200:
                raise GoogleDriveError(f"Drive subfolder lookup failed ({resp.status_code}): {resp.text[:300]}")
            files = resp.json().get("files", [])
            if files:
                fid = files[0]["id"]
            else:
                fid = self._create_folder(part, parent_id=parent)
            self._folder_cache[built] = fid
            parent = fid
        return parent

    def find_file(self, name: str, folder_rel_path: str) -> dict[str, Any] | None:
        parent = self.ensure_folder_path(folder_rel_path)
        q = f"name = '{self._escape_q(name)}' and '{parent}' in parents and trashed = false"
        resp = self._session.get(
            DRIVE_FILES_URL,
            params={"q": q, "fields": "files(id,name,mimeType,size,modifiedTime)", "pageSize": 5},
            headers=self._headers(),
            timeout=20,
        )
        if resp.status_code != 200:
            raise GoogleDriveError(f"Drive file lookup failed ({resp.status_code}): {resp.text[:300]}")
        files = resp.json().get("files", [])
        return files[0] if files else None

    def list_files(self, folder_rel_path: str) -> list[dict[str, Any]]:
        parent = self.ensure_folder_path(folder_rel_path)
        out: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {
                "q": f"'{parent}' in parents and trashed = false and mimeType != '{FOLDER_MIME}'",
                "fields": "nextPageToken,files(id,name,mimeType,size,modifiedTime)",
                "orderBy": "name",
                "pageSize": 200,
            }
            if page_token:
                params["pageToken"] = page_token
            resp = self._session.get(DRIVE_FILES_URL, params=params, headers=self._headers(), timeout=25)
            if resp.status_code != 200:
                raise GoogleDriveError(f"Drive list_files failed ({resp.status_code}): {resp.text[:300]}")
            data = resp.json()
            out.extend(data.get("files", []))
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return out

    def upload_bytes(
        self,
        name: str,
        folder_rel_path: str,
        content: bytes,
        mime_type: str = "application/octet-stream",
        overwrite: bool = False,
    ) -> dict[str, Any]:
        parent = self.ensure_folder_path(folder_rel_path)
        existing = self.find_file(name, folder_rel_path) if overwrite else None

        boundary = f"inv_boundary_{int(time.time() * 1000)}"
        if existing:
            metadata = {"name": name}
            url = f"{DRIVE_UPLOAD_URL}/{existing['id']}"
            method = "PATCH"
        else:
            metadata = {"name": name, "parents": [parent]}
            url = DRIVE_UPLOAD_URL
            method = "POST"

        body = (
            f"--{boundary}\r\n"
            "Content-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(metadata)}\r\n"
            f"--{boundary}\r\n"
            f"Content-Type: {mime_type}\r\n\r\n"
        ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")

        resp = self._session.request(
            method,
            url,
            params={"uploadType": "multipart", "fields": "id,name,size,modifiedTime"},
            headers=self._headers({"Content-Type": f"multipart/related; boundary={boundary}"}),
            data=body,
            timeout=60,
        )
        if resp.status_code not in (200, 201):
            raise GoogleDriveError(f"Drive upload '{name}' failed ({resp.status_code}): {resp.text[:300]}")
        return resp.json()

    def upload_file(
        self, local_path: Path, folder_rel_path: str, remote_name: str | None = None, mime_type: str = "application/octet-stream", overwrite: bool = True
    ) -> dict[str, Any]:
        return self.upload_bytes(
            name=remote_name or local_path.name,
            folder_rel_path=folder_rel_path,
            content=local_path.read_bytes(),
            mime_type=mime_type,
            overwrite=overwrite,
        )

    def download_bytes(self, file_id: str) -> bytes:
        resp = self._session.get(
            f"{DRIVE_FILES_URL}/{file_id}",
            params={"alt": "media"},
            headers=self._headers(),
            timeout=60,
        )
        if resp.status_code != 200:
            raise GoogleDriveError(f"Drive download '{file_id}' failed ({resp.status_code}): {resp.text[:300]}")
        return resp.content

    def delete_file(self, file_id: str) -> None:
        resp = self._session.delete(
            f"{DRIVE_FILES_URL}/{file_id}",
            headers=self._headers(),
            timeout=20,
        )
        if resp.status_code not in (200, 204, 404):
            raise GoogleDriveError(f"Drive delete '{file_id}' failed ({resp.status_code}): {resp.text[:200]}")
