"""Photos and documents: first staged next to the review form, then filed with the saved intake."""
from __future__ import annotations

import logging
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from ..errors import InvalidInput, NotFound
from ..uploads import MIME_BY_SUFFIX, Upload
from .engine import FileCopy, StoreEngine
from .remote import STAGING

log = logging.getLogger(__name__)

PHOTOS = "intake_photos"  # folder in Drive
_LOCAL_STAGING = StoreEngine.LOCAL_STAGING
_TOKEN = re.compile(r"[0-9a-f]{32}_[\w.-]{1,120}")
_NAME_PREFIX = {".pdf": "doc", ".txt": "note", ".csv": "note"}


def _checked_token(token: str) -> str:
    if not _TOKEN.fullmatch(token) or ".." in token:
        raise InvalidInput("This is not a valid file reference.")
    return token


class AttachmentOps(StoreEngine):
    # ---------- Before the intake is saved ----------

    def stage_file(self, upload: Upload) -> dict[str, Any]:
        """Keep an uploaded file until the user has checked and saved the intake."""
        token = f"{uuid.uuid4().hex}_{upload.safe_name()}"
        self.disk.write_file(f"{_LOCAL_STAGING}/{token}", upload.content)
        if self.write_through:  # the save may be handled by another server
            self.drive.upload_bytes(token, self._remote.path(STAGING), upload.content, upload.mime)
        return {
            "token": token,
            "original_filename": upload.name,
            "content_type": upload.mime,
            "size_bytes": len(upload.content),
            "preview_url": f"/api/staging/{token}",
        }

    def open_staged(self, token: str) -> Path:
        _checked_token(token)
        path = self.fetch_file(f"{_LOCAL_STAGING}/{token}", STAGING, token)
        if path is None:
            raise NotFound("This file is no longer available.")
        return path

    @staticmethod
    def _checked_tokens(tokens: list[str]) -> list[str]:
        return [_checked_token(token) for token in dict.fromkeys(tokens)]

    def _find_staged(self, tokens: list[str]) -> list[str]:
        """The files that are still waiting to be filed."""
        missing = {token for token in tokens if not self.disk.file_path(f"{_LOCAL_STAGING}/{token}").is_file()}
        if missing and self.write_through:
            missing -= {file["name"] for file in self.drive.list_files(self._remote.path(STAGING))}
        return [token for token in tokens if token not in missing]

    # ---------- Once the intake is saved ----------

    @staticmethod
    def _image_records(tokens: list[str], doc_id: int, folder: str, now: str, new_id: Any) -> list[dict[str, Any]]:
        records = []
        for number, token in enumerate(tokens, start=1):
            suffix = Path(token).suffix.lower()
            suffix = suffix if suffix in MIME_BY_SUFFIX else ".jpg"
            records.append({
                "image_id": new_id(),
                "doc_id": doc_id,
                "original_filename": original_name(token),
                "stored_rel_path": f"{folder}/{_NAME_PREFIX.get(suffix, 'photo')}_{number}{suffix}",
                "content_type": MIME_BY_SUFFIX[suffix],
                "staging_token": token,
                "created_at": now,
            })
        return records

    def _file_photos(self, images: list[dict[str, Any]]) -> list[str]:
        """Move staged files to their final place. One that fails stays staged and is filed when it is opened."""
        def file_one(image: dict[str, Any]) -> str:
            try:
                self._file_photo(image)
                return ""
            except Exception as exc:
                log.warning("Could not file %s yet: %s", image["stored_rel_path"], exc)
                return f"{image['original_filename']} is saved, but still has to be moved to its folder in Google Drive."

        with ThreadPoolExecutor(max_workers=4) as pool:
            return [warning for warning in pool.map(file_one, images) if warning]

    def _file_photo(self, image: dict[str, Any]) -> None:
        relative, token = image["stored_rel_path"], image["staging_token"]
        folder, name = f"{PHOTOS}/{relative.rsplit('/', 1)[0]}", relative.rsplit("/", 1)[1]
        staged = self.disk.file_path(f"{_LOCAL_STAGING}/{token}")
        content = staged.read_bytes() if staged.is_file() else None
        if self.write_through:
            if file := self.drive.find_file(token, self._remote.path(STAGING)):
                self.drive.move_file(file, self._remote.path(folder), name)
            elif content is not None:
                self.drive.upload_bytes(name, self._remote.path(folder), content, image["content_type"])
            if content is not None:
                self.disk.write_file(f"uploads/{relative}", content)
        elif content is not None:
            self.store_files([FileCopy(f"uploads/{relative}", folder, name, content, image["content_type"])])
        staged.unlink(missing_ok=True)

    def open_photo(self, relative: str) -> Path:
        """A filed photo or document, wherever it currently is."""
        if "/" not in relative.strip("/"):
            raise InvalidInput("Invalid file path.")
        local = self.disk.file_path(f"uploads/{relative}")
        folder, name = relative.rsplit("/", 1)
        with self._lock:
            image = next((row for row in self._state["source_document_images"].values() if row["stored_rel_path"] == relative), None)
        if image is None or not local.is_relative_to(self.disk.file_path("uploads")):
            raise NotFound("This photo does not exist.")
        path = self.fetch_file(f"uploads/{relative}", f"{PHOTOS}/{folder}", name)
        if path is None and image.get("staging_token"):
            self._file_photo(image)
            path = self.fetch_file(f"uploads/{relative}", f"{PHOTOS}/{folder}", name)
        if path is None:
            raise NotFound("This photo is no longer in Google Drive.")
        return path


def original_name(token: str) -> str:
    return token.split("_", 1)[1]
