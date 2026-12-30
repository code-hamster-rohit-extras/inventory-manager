"""Authenticated symmetric encryption (Fernet) for protecting per-user OAuth refresh tokens."""
from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from .config import APP_PASSCODE, SESSION_SECRET


def _fernet() -> Fernet:
    seed = (SESSION_SECRET or APP_PASSCODE or "inventory-manager-local-dev-key").encode("utf-8")
    key = base64.urlsafe_b64encode(hashlib.sha256(b"inv-token-enc-v1:" + seed).digest())
    return Fernet(key)


def encrypt_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    if not ciphertext:
        return ""
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, Exception):
        return ""
