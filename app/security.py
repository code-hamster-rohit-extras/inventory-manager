"""Signed session cookies, and encryption for the Google tokens that are stored in them."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from . import config
from .errors import StoreUnavailable
from .store.local import write_atomic

log = logging.getLogger(__name__)

SESSION_COOKIE = "inv_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 30
MIN_SECRET_LENGTH = 16
_ID = re.compile(r"[\w-]{1,80}", re.ASCII)

USER_DRIVE = "user_drive"  # the workspace is in the Google Drive of the signed-in user
MASTER_DRIVE = "master_drive"  # it is in the operator's Drive, or on this computer


@dataclass(frozen=True)
class User:
    id: str
    workspace: str
    name: str
    email: str = ""
    role: str = "OWNER"
    drive_mode: str = USER_DRIVE
    refresh_token: str = ""

    @property
    def owner_id(self) -> str:
        """Identifies the workspace towards people it is shared with."""
        return self.id if self.drive_mode == USER_DRIVE else self.workspace


LOCAL_OWNER = User("local", "default", "Owner", drive_mode=MASTER_DRIVE)


def setup_problem() -> str:
    """What stops people from signing in, in words for whoever runs the app."""
    if config.IS_VERCEL and not config.SESSION_SECRET:
        return "SESSION_SECRET is not set. Add a long random value to the project's environment variables and deploy again."
    if config.IS_VERCEL and not config.GOOGLE_SIGN_IN_ENABLED:
        return "Google sign-in is not set up. Add GDRIVE_WEB_CLIENT_ID and GOOGLE_WEB_CLIENT_SECRET to the project's environment variables."
    return ""


@lru_cache(maxsize=1)
def _secret() -> bytes:
    if config.SESSION_SECRET:
        if len(config.SESSION_SECRET) < MIN_SECRET_LENGTH:
            log.warning("SESSION_SECRET is short and could be guessed. Use at least 32 random characters.")
        return config.SESSION_SECRET.encode()
    if config.IS_VERCEL:  # a well-known or per-server key would let anybody in, or sign everybody out
        raise StoreUnavailable(setup_problem(), code="not_configured")
    path = config.APP_CACHE_DIR / "session_secret"
    try:
        if stored := path.read_bytes().strip():
            return stored
    except OSError:
        pass
    created = secrets.token_hex(32).encode()
    write_atomic(path, created)
    return created


# ---------- Encryption ----------

def _fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"inv-token-enc-v1:" + _secret()).digest()))


def encrypt(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode("ascii") if text else ""


def decrypt(token: str) -> str:
    """The original text, or "" when it was encrypted with another key or has been tampered with."""
    try:
        return _fernet().decrypt(token.encode()).decode() if token else ""
    except (InvalidToken, UnicodeDecodeError):
        return ""


# ---------- Sessions ----------

def _signature(body: str) -> str:
    return hmac.new(_secret(), body.encode(), hashlib.sha256).hexdigest()


def create_session(user: User) -> str:
    payload = {
        "uid": user.id, "tid": user.workspace, "uname": user.email or user.name, "email": user.email, "name": user.name,
        "role": user.role, "drive_mode": user.drive_mode, "exp": int(time.time()) + SESSION_MAX_AGE,
    }
    if user.refresh_token:
        payload["ert"] = encrypt(user.refresh_token)
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode("ascii").rstrip("=")
    return f"{body}.{_signature(body)}"


def _read(cookie: str) -> dict[str, Any] | None:
    body, dot, signature = cookie.rpartition(".")
    if not dot or not hmac.compare_digest(signature.encode("utf-8", "replace"), _signature(body).encode()):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        usable = int(payload["exp"]) > time.time() and _ID.fullmatch(payload["uid"]) and _ID.fullmatch(payload["tid"])
        return payload if usable else None
    except (ValueError, KeyError, TypeError):
        return None


def read_session(cookie: str) -> User | None:
    """The signed-in user, or None when the cookie is missing, expired or was not issued by this app."""
    payload = _read(cookie) if cookie else None
    if payload is None:
        return None
    username = payload.get("uname") or ""
    return User(
        id=payload["uid"],
        workspace=payload["tid"],
        name=payload.get("name") or username or "Owner",
        email=(payload.get("email") or (username if "@" in username else "")).lower(),
        role=payload.get("role") or "OWNER",
        drive_mode=payload.get("drive_mode") or USER_DRIVE,
        refresh_token=decrypt(payload.get("ert") or ""),
    )


def should_renew(cookie: str) -> bool:
    """True once half of the session has passed, so that people who use the app stay signed in."""
    payload = _read(cookie) if cookie else None
    return payload is not None and int(payload["exp"]) - time.time() < SESSION_MAX_AGE / 2
