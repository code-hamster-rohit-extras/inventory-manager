"""Stateless HMAC-SHA256 session cookies for Google Sign-In."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

from .config import APP_PASSCODE, SESSION_SECRET
from .crypto import decrypt_secret, encrypt_secret

SESSION_COOKIE = "inv_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 30


def _signing_key() -> bytes:
    raw = SESSION_SECRET or APP_PASSCODE or "inventory-manager-local-dev-key"
    return raw.encode("utf-8")


def create_session_token(user: dict[str, Any], google_refresh_token: str = "") -> str:
    payload: dict[str, Any] = {
        "uid": user["user_id"],
        "tid": user["tenant_id"],
        "uname": user["username"],
        "email": user.get("email") or (user["username"] if "@" in user["username"] else ""),
        "name": user.get("display_name") or user["username"],
        "role": user.get("role", "OWNER"),
        "drive_mode": user.get("drive_mode", "user_drive"),
        "exp": int(time.time()) + SESSION_MAX_AGE,
    }
    if google_refresh_token:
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
