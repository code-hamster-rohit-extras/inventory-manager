"""Fast, stateless multi-user authentication & workspace registry (scrypt + signed cookies).

Sessions are verified purely via HMAC-SHA256 in < 0.05 ms (zero Drive/DB call per request).
User registry lives in `_system/users.json` (cached in memory per warm instance).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import APP_CACHE_DIR, APP_PASSCODE, SESSION_SECRET
from .crypto import decrypt_secret, encrypt_secret
from .gdrive_client import GoogleDriveClient

USERS_CACHE_FILE = APP_CACHE_DIR / "users_cache.json"
DRIVE_USERS_FOLDER = "_system"
DRIVE_USERS_NAME = "users.json"
SESSION_COOKIE = "inv_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 30  # 30 days


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _signing_key() -> bytes:
    raw = SESSION_SECRET or APP_PASSCODE or "inventory-manager-local-dev-key"
    return raw.encode("utf-8")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        alg, salt_b64, dk_b64 = stored.split("$", 2)
        if alg != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def create_session_token(user: dict[str, Any], google_refresh_token: str = "") -> str:
    payload: dict[str, Any] = {
        "uid": user["user_id"],
        "tid": user["tenant_id"],
        "uname": user["username"],
        "email": user.get("email") or (user["username"] if "@" in user["username"] else ""),
        "name": user.get("display_name") or user["username"],
        "role": user.get("role", "OWNER"),
        "drive_mode": user.get("drive_mode", "master_drive"),
        "exp": int(time.time()) + SESSION_MAX_AGE,
    }
    if google_refresh_token:
        # Encrypted inside the user's own HttpOnly cookie (never persisted to server unless they opt in to sharing!)
        payload["ert"] = encrypt_secret(google_refresh_token)
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(_signing_key(), raw.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"


def get_session_refresh_token(session: dict[str, Any] | None) -> str:
    if not session or not session.get("ert"):
        return ""
    return decrypt_secret(session["ert"])


def verify_session_token(token: str) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    raw, sig = token.rsplit(".", 1)
    expected = hmac.new(_signing_key(), raw.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        padded = raw + "=" * (-len(raw) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        if not data.get("tid") or not data.get("uid"):
            return None
        return data
    except Exception:
        return None


def _clean_username(value: str) -> str:
    return re.sub(r"\s+", "", (value or "").strip().lower())


def _gen_invite_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


class AuthRegistry:
    """Thread-safe multi-user / multi-tenant registry cached in memory & persisted to Drive."""

    def __init__(self, drive: GoogleDriveClient | None = None, write_through: bool = False) -> None:
        self._lock = threading.RLock()
        self._drive = drive
        self._write_through = write_through
        self._users_file_id = ""
        self._initialized = False
        self._data: dict[str, Any] = {"users": {}, "tenants": {}}

    def set_backend(self, drive: GoogleDriveClient | None, write_through: bool) -> None:
        with self._lock:
            self._drive = drive
            self._write_through = write_through

    def ensure_loaded(self, force_remote: bool = False) -> None:
        with self._lock:
            if self._initialized and not force_remote:
                return
            loaded = False
            if self._drive is not None:
                try:
                    meta = self._drive.find_file(DRIVE_USERS_NAME, DRIVE_USERS_FOLDER)
                    if meta:
                        self._users_file_id = meta["id"]
                        raw = json.loads(self._drive.download_bytes(meta["id"]).decode("utf-8"))
                        self._data = {"users": raw.get("users", {}), "tenants": raw.get("tenants", {})}
                        self._save_local_cache()
                        loaded = True
                except Exception:
                    pass
            if not loaded and USERS_CACHE_FILE.exists():
                try:
                    raw = json.loads(USERS_CACHE_FILE.read_text(encoding="utf-8"))
                    self._data = {"users": raw.get("users", {}), "tenants": raw.get("tenants", {})}
                except Exception:
                    pass
            # Ensure the existing owner workspace ("default") exists as a tenant record if legacy data lives there
            if "default" not in self._data["tenants"]:
                self._data["tenants"]["default"] = {
                    "tenant_id": "default",
                    "name": "Primary Workspace",
                    "invite_code": _gen_invite_code(),
                    "created_at": _utc_now(),
                }
            self._initialized = True

    def _save_local_cache(self) -> None:
        USERS_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = USERS_CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(USERS_CACHE_FILE)

    def _persist(self) -> None:
        self._save_local_cache()
        if self._drive is not None:
            content = json.dumps(self._data, ensure_ascii=False).encode("utf-8")
            res = self._drive.upload_bytes(
                name=DRIVE_USERS_NAME,
                folder_rel_path=DRIVE_USERS_FOLDER,
                content=content,
                mime_type="application/json",
                overwrite=True,
                file_id=self._users_file_id,
            )
            if res.get("id"):
                self._users_file_id = res["id"]

    def has_users(self) -> bool:
        self.ensure_loaded()
        with self._lock:
            return len(self._data["users"]) > 0

    def has_owner_for_default(self) -> bool:
        self.ensure_loaded()
        with self._lock:
            return any(u.get("tenant_id") == "default" for u in self._data["users"].values())

    def get_tenant(self, tenant_id: str) -> dict[str, Any] | None:
        self.ensure_loaded()
        with self._lock:
            t = self._data["tenants"].get(tenant_id)
            return dict(t) if t else None

    def get_team_members(self, tenant_id: str) -> list[dict[str, Any]]:
        self.ensure_loaded()
        with self._lock:
            out = []
            for u in self._data["users"].values():
                if u.get("tenant_id") == tenant_id:
                    out.append(
                        {
                            "user_id": u["user_id"],
                            "username": u["username"],
                            "display_name": u.get("display_name") or u["username"],
                            "role": u.get("role", "STAFF"),
                            "created_at": u.get("created_at", ""),
                        }
                    )
            out.sort(key=lambda x: x["created_at"])
            return out

    def regenerate_invite_code(self, tenant_id: str) -> str:
        self.ensure_loaded()
        with self._lock:
            if tenant_id not in self._data["tenants"]:
                raise ValueError("Workspace not found.")
            code = _gen_invite_code()
            self._data["tenants"][tenant_id]["invite_code"] = code
            self._persist()
            return code

    def register_user(
        self,
        username: str,
        password: str,
        display_name: str = "",
        business_name: str = "",
        invite_code: str = "",
        claim_default_with_passcode: str = "",
    ) -> dict[str, Any]:
        self.ensure_loaded()
        uname = _clean_username(username)
        if len(uname) < 3:
            raise ValueError("Username or email must be at least 3 characters.")
        if len(password or "") < 6:
            raise ValueError("Password must be at least 6 characters.")

        with self._lock:
            if uname in self._data["users"]:
                # Pull once from Drive in case another warm lambda registered same username
                self.ensure_loaded(force_remote=True)
                if uname in self._data["users"]:
                    raise ValueError("That username/email is already registered. Please sign in.")

            role = "OWNER"
            code = (invite_code or "").strip().upper()
            if claim_default_with_passcode:
                if not APP_PASSCODE or not hmac.compare_digest(claim_default_with_passcode.strip(), APP_PASSCODE):
                    raise ValueError("Invalid workspace passcode.")
                tenant_id = "default"
                role = "OWNER"
            elif code:
                match = next(
                    (tid for tid, t in self._data["tenants"].items() if (t.get("invite_code") or "").upper() == code),
                    None,
                )
                if not match:
                    raise ValueError("Invalid workspace invite code.")
                tenant_id = match
                role = "STAFF"
            elif not self._data["users"]:
                # Very first account automatically owns the existing "default" workspace (preserves all prior data!)
                tenant_id = "default"
                if business_name.strip():
                    self._data["tenants"]["default"]["name"] = business_name.strip()
            else:
                tenant_id = f"ws_{uuid.uuid4().hex[:10]}"
                self._data["tenants"][tenant_id] = {
                    "tenant_id": tenant_id,
                    "name": (business_name or display_name or uname).strip(),
                    "invite_code": _gen_invite_code(),
                    "created_at": _utc_now(),
                }

            user = {
                "user_id": f"u_{uuid.uuid4().hex[:10]}",
                "username": uname,
                "display_name": (display_name or uname.split("@")[0]).strip(),
                "password_hash": hash_password(password),
                "tenant_id": tenant_id,
                "role": role,
                "created_at": _utc_now(),
            }
            self._data["users"][uname] = user
            self._persist()
            return dict(user)

    def authenticate(self, username: str, password: str) -> dict[str, Any] | None:
        self.ensure_loaded()
        uname = _clean_username(username)
        with self._lock:
            user = self._data["users"].get(uname)
            if not user and self._drive is not None:
                # One remote refresh in case another Vercel instance just registered this user
                self.ensure_loaded(force_remote=True)
                user = self._data["users"].get(uname)
            if not user:
                return None
            if not verify_password(password or "", user.get("password_hash", "")):
                return None
            return dict(user)

    def legacy_passcode_session(self, passcode: str) -> dict[str, Any] | None:
        """Allow existing APP_PASSCODE to log into the 'default' workspace cleanly."""
        if not APP_PASSCODE or not hmac.compare_digest((passcode or "").strip(), APP_PASSCODE):
            return None
        return {
            "user_id": "owner_default",
            "username": "owner",
            "display_name": "Owner",
            "tenant_id": "default",
            "role": "OWNER",
        }
