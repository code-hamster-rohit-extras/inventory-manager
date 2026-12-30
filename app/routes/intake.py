"""Supplier bills: read by AI or typed in, saved as stock, and looked up again with their photos."""
from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import FileResponse

from .. import config, extraction
from ..errors import InvalidInput, StoreUnavailable, TooManyRequests
from ..store import InventoryStore
from ..uploads import MIME_BY_SUFFIX, Upload, identify
from .deps import CurrentUser, RequestKey, Workspace
from .schemas import Intake

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

_MB = 1024 * 1024


class _Pace:
    """Keeps a single user from using up everybody's AI quota. Counted per server, so only roughly."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._times: dict[str, deque[float]] = defaultdict(deque)

    def check(self, user_id: str) -> None:
        now = time.monotonic()
        with self._lock:
            times = self._times[user_id]
            while times and now - times[0] > 60:
                times.popleft()
            if len(times) >= config.AI_REQUESTS_PER_MINUTE:
                raise TooManyRequests("That was a lot of bills in one minute. Wait a moment, then try again.")
            times.append(now)


_pace = _Pace()


@router.post("/intake/extract")
def extract(
    store: Workspace, user: CurrentUser,
    files: Annotated[list[UploadFile] | None, File()] = None, text: Annotated[str, Form(max_length=50_000)] = "",
) -> dict[str, Any]:
    """Read a bill with AI. Nothing is saved except the files, which wait for the user's confirmation."""
    uploads = _read_uploads(files or [])
    material = extraction.prepare(uploads, text)
    _pace.check(user.id)
    if text.strip():
        uploads.append(Upload(text.strip().encode(), "pasted_note.txt", ".txt"))
    with ThreadPoolExecutor(max_workers=4) as pool:
        staging = [pool.submit(store.stage_file, upload) for upload in uploads]
        try:
            extracted = extraction.extract_bill(material, store)
        except StoreUnavailable as exc:
            # The user can go on by typing the bill, with the photos already attached.
            exc.details["staged_images"] = _collect(staging, uploads)[0]
            raise
        staged, warnings = _collect(staging, uploads)
    return {
        "extracted": extracted,
        "staged_images": staged,
        "duplicates": store.find_duplicate_documents(extracted["company_name"], extracted["bill_no"], extracted["bill_date"]),
        "warnings": warnings,
    }


def _read_uploads(files: list[UploadFile]) -> list[Upload]:
    if len(files) > config.MAX_UPLOAD_FILES:
        raise InvalidInput(f"At most {config.MAX_UPLOAD_FILES} files can be sent at once.")
    uploads, size = [], 0
    for file in files:
        content = file.file.read()
        size += len(content)
        if size > config.MAX_UPLOAD_BYTES:
            raise InvalidInput(f"These files are too large. Up to {config.MAX_UPLOAD_BYTES / _MB:.0f} MB can be sent at once.")
        if content:
            uploads.append(identify(content, file.filename or ""))
    return uploads


def _collect(staging: list[Future[dict[str, Any]]], uploads: list[Upload]) -> tuple[list[dict[str, Any]], list[str]]:
    """The stored files, and a warning for each one that could not be stored."""
    staged, warnings = [], []
    for future, upload in zip(staging, uploads, strict=True):
        try:
            staged.append(future.result())
        except Exception as exc:
            log.warning("Could not keep an uploaded file: %s", exc)
            warnings.append(f"'{upload.name}' was read, but could not be stored with the bill.")
    return staged, warnings


@router.post("/intake/commit")
def commit(store: Workspace, body: Intake, key: RequestKey) -> dict[str, Any]:
    payload = body.model_dump()
    return store.commit_intake(payload, payload.pop("staging_tokens"), key)


@router.get("/intake/documents")
def list_documents(store: Workspace) -> list[dict[str, Any]]:
    return store.list_source_documents()


@router.get("/intake/documents/{doc_id}")
def get_document(store: Workspace, doc_id: int) -> dict[str, Any]:
    return store.get_source_document(doc_id)


# ---------- Photos and documents ----------

@router.get("/staging/{token}")
def staged_file(store: Workspace, token: str) -> FileResponse:
    return _show(store.open_staged(token))


@router.get("/uploads/{path:path}")
def filed_photo(store: Workspace, path: str) -> FileResponse:
    return photo_response(store, path)


def photo_response(store: InventoryStore, path: str) -> FileResponse:
    return _show(store.open_photo(path))


def _show(path: Path) -> FileResponse:
    """The type follows from the extension, which was chosen by looking at the content. Never HTML or SVG."""
    mime = MIME_BY_SUFFIX.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=mime, headers={"Content-Disposition": "inline", "Cache-Control": "private, max-age=86400"})
