"""Opt-in view-only workspace sharing registry (separate from main app UI).

Default for every user: `visible = False` — their OAuth refresh token NEVER touches
this registry. Only when a user explicitly opts in to be visible to authorized emails
is their Fernet-encrypted refresh token stored here so viewers can read their Drive
in strict view-only mode. Turning visibility OFF wipes the encrypted token immediately.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any

from .config import APP_CACHE_DIR
from .crypto import decrypt_secret, encrypt_secret
from .gdrive_client import GoogleDriveClient

SHARING_CACHE_FILE = APP_CACHE_DIR / "sharing_cache.json"
DRIVE_SHARING_FOLDER = "_system"
DRIVE_SHARING_NAME = "sharing.json"
CACHE_TTL_SEC = 45.0


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_email(email: str | None) -> str:
    return re.sub(r"\s+", "", (email or "").strip().lower())


def is_valid_email(email: str) -> bool:
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email))


def _friendly_drive_error(exc: Exception) -> str:
    msg = str(exc)
    low = msg.lower()
    if any(k in low for k in ("deleted_client", "invalid_client", "unauthorized_client", "invalid_grant")):
        return (
            "Sharing storage needs a fresh GDRIVE_REFRESH_TOKEN for the current Web OAuth client. "
            "Run scripts/setup_gdrive_oauth.py once and update GDRIVE_REFRESH_TOKEN in Vercel / .env."
        )
    if "404" in low or "file not found" in low:
        return (
            "Sharing registry folder (GDRIVE_ROOT_FOLDER_ID) was not found in Google Drive. "
            "Run scripts/setup_gdrive_oauth.py or clear GDRIVE_ROOT_FOLDER_ID and redeploy."
        )
    return f"Sharing registry storage error: {msg[:200]}"


class SharingRegistry:
    def __init__(self, master_drive: GoogleDriveClient | None = None) -> None:
        self._lock = threading.RLock()
        self._drive = master_drive
        self._file_id = ""
        self._initialized = False
        self._last_pull_ts = 0.0
        self._last_error = ""
        self._owners: dict[str, dict[str, Any]] = {}  # owner_id -> record

    def get_health(self) -> dict[str, Any]:
        with self._lock:
            if not self._last_error:
                return {"registry_ok": True, "registry_error": ""}
            return {"registry_ok": False, "registry_error": self._last_error}

    def ensure_loaded(self, force_remote: bool = False) -> None:
        with self._lock:
            now = time.time()
            if self._initialized and not force_remote and (now - self._last_pull_ts < CACHE_TTL_SEC):
                return
            loaded = False
            if self._drive is not None:
                try:
                    meta = self._drive.find_file(DRIVE_SHARING_NAME, DRIVE_SHARING_FOLDER)
                    if meta:
                        self._file_id = meta["id"]
                        raw = json.loads(self._drive.download_bytes(meta["id"]).decode("utf-8"))
                        self._owners = raw.get("owners", {})
                        self._save_local_cache()
                        loaded = True
                    self._last_error = ""
                    self._last_pull_ts = now
                except Exception as exc:
                    self._last_error = _friendly_drive_error(exc)
            if not loaded and not self._initialized and SHARING_CACHE_FILE.exists():
                try:
                    raw = json.loads(SHARING_CACHE_FILE.read_text(encoding="utf-8"))
                    self._owners = raw.get("owners", {})
                except Exception:
                    self._owners = {}
            self._initialized = True

    def _save_local_cache(self) -> None:
        SHARING_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SHARING_CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"owners": self._owners}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(SHARING_CACHE_FILE)

    def _persist(self) -> None:
        if self._drive is not None:
            content = json.dumps({"owners": self._owners}, ensure_ascii=False).encode("utf-8")
            try:
                res = self._drive.upload_bytes(
                    name=DRIVE_SHARING_NAME,
                    folder_rel_path=DRIVE_SHARING_FOLDER,
                    content=content,
                    mime_type="application/json",
                    overwrite=True,
                    file_id=self._file_id,
                )
            except Exception as exc:
                self._last_error = _friendly_drive_error(exc)
                raise RuntimeError(self._last_error) from exc
            if res.get("id"):
                self._file_id = res["id"]
            self._last_error = ""
            self._last_pull_ts = time.time()
        self._save_local_cache()

    def get_my_settings(self, owner_id: str, owner_email: str, display_name: str = "") -> dict[str, Any]:
        self.ensure_loaded()
        with self._lock:
            rec = self._owners.get(owner_id)
            if not rec:
                return {
                    "owner_id": owner_id,
                    "owner_email": normalize_email(owner_email),
                    "display_name": display_name,
                    "business_name": "",
                    "visible": False,
                    "allowed_emails": [],
                    "updated_at": "",
                }
            return {
                "owner_id": owner_id,
                "owner_email": rec.get("owner_email", normalize_email(owner_email)),
                "display_name": rec.get("display_name", display_name),
                "business_name": rec.get("business_name", ""),
                "visible": bool(rec.get("visible", False)),
                "allowed_emails": list(rec.get("allowed_emails") or []),
                "updated_at": rec.get("updated_at", ""),
            }

    def update_my_settings(
        self,
        owner_id: str,
        owner_email: str,
        display_name: str,
        business_name: str,
        visible: bool,
        allowed_emails: list[str],
        refresh_token: str,
        root_folder_name: str = "inventory-manager",
        drive_mode: str = "user_drive",
    ) -> dict[str, Any]:
        clean_owner_email = normalize_email(owner_email)
        clean_viewers: list[str] = []
        for raw in allowed_emails or []:
            em = normalize_email(raw)
            if not em:
                continue
            if not is_valid_email(em):
                raise ValueError(f"Invalid email address: {raw}")
            if em != clean_owner_email and em not in clean_viewers:
                clean_viewers.append(em)

        if visible and drive_mode == "user_drive" and not refresh_token:
            raise ValueError("Cannot enable visibility without a connected Google Drive session. Please sign in with Google again.")

        self.ensure_loaded(force_remote=True)
        with self._lock:
            # Wipe encrypted refresh token immediately whenever owner turns visibility OFF!
            had_prev = owner_id in self._owners
            prev_rec = self._owners.get(owner_id)
            enc_tok = encrypt_secret(refresh_token) if (visible and drive_mode == "user_drive") else ""
            self._owners[owner_id] = {
                "owner_id": owner_id,
                "owner_email": clean_owner_email,
                "display_name": (display_name or clean_owner_email).strip(),
                "business_name": (business_name or display_name or clean_owner_email).strip(),
                "visible": bool(visible),
                "allowed_emails": clean_viewers,
                "drive_mode": drive_mode,
                "root_folder_name": root_folder_name,
                "enc_refresh_token": enc_tok,
                "updated_at": _utc_now(),
            }
            try:
                self._persist()
            except Exception:
                if had_prev and prev_rec is not None:
                    self._owners[owner_id] = prev_rec
                else:
                    self._owners.pop(owner_id, None)
                raise
            return self.get_my_settings(owner_id, clean_owner_email, display_name)

    def list_shared_with_me(self, viewer_email: str) -> list[dict[str, Any]]:
        em = normalize_email(viewer_email)
        if not em:
            return []
        self.ensure_loaded()
        with self._lock:
            out = []
            for rec in self._owners.values():
                if not rec.get("visible"):
                    continue
                allowed = [normalize_email(e) for e in (rec.get("allowed_emails") or [])]
                if em in allowed:
                    out.append(
                        {
                            "owner_id": rec["owner_id"],
                            "owner_email": rec.get("owner_email", ""),
                            "display_name": rec.get("display_name", ""),
                            "business_name": rec.get("business_name", ""),
                            "updated_at": rec.get("updated_at", ""),
                        }
                    )
            out.sort(key=lambda x: (x["business_name"] or x["display_name"]).lower())
            return out

    def authorize_and_get_owner_access(self, owner_id: str, viewer_email: str) -> dict[str, Any] | None:
        """Strictly verify owner opted in (`visible=True`) AND explicitly listed viewer_email."""
        em = normalize_email(viewer_email)
        if not em:
            return None
        self.ensure_loaded()
        with self._lock:
            rec = self._owners.get(owner_id)
            if not rec or not rec.get("visible"):
                return None
            allowed = [normalize_email(e) for e in (rec.get("allowed_emails") or [])]
            if em not in allowed:
                return None
            return {
                "owner_id": rec["owner_id"],
                "owner_email": rec.get("owner_email", ""),
                "display_name": rec.get("display_name", ""),
                "business_name": rec.get("business_name", ""),
                "drive_mode": rec.get("drive_mode", "user_drive"),
                "root_folder_name": rec.get("root_folder_name", "inventory-manager"),
                "refresh_token": decrypt_secret(rec.get("enc_refresh_token", "")),
            }
