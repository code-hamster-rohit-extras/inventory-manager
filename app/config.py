"""Settings read once from the environment (.env locally, project variables on Vercel).

A malformed optional value falls back to its default instead of stopping the app from starting.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)


def _text(name: str, default: str = "") -> str:
    return (os.getenv(name) or "").strip() or default


def _first(*names: str) -> str:
    return next((value for name in names if (value := _text(name))), "")


def _flag(name: str, default: bool) -> bool:
    value = _text(name).lower()
    return default if not value else value in {"1", "true", "yes", "on"}


def _number(name: str, default: float, minimum: float, maximum: float) -> float:
    try:
        value = float(_text(name, str(default)))
    except ValueError:
        value = default
    return min(max(value, minimum), maximum)


# ---------- Runtime ----------

# Serverless hosts are read-only outside /tmp and may run several short-lived copies of the app.
IS_VERCEL = _flag("VERCEL", False) or bool(_text("VERCEL_ENV")) or not os.access(BASE_DIR, os.W_OK)

if IS_VERCEL:
    APP_CACHE_DIR = Path("/tmp/inventory_cache")
else:
    APP_CACHE_DIR = Path(_text("APP_CACHE_DIR", "temp_cache"))
    if not APP_CACHE_DIR.is_absolute():
        APP_CACHE_DIR = BASE_DIR / APP_CACHE_DIR
APP_CACHE_DIR.mkdir(parents=True, exist_ok=True)

APP_TIMEZONE = _text("APP_TIMEZONE", "Asia/Kolkata")
LOG_LEVEL = _text("LOG_LEVEL", "INFO").upper()
DEFAULT_BUSINESS_NAME = _text("DEFAULT_BUSINESS_NAME", "Medical Stock & Supply")

# Vercel rejects request bodies above 4.5 MB before they reach the app.
MAX_UPLOAD_BYTES = int(_number("MAX_UPLOAD_MB", 4.2 if IS_VERCEL else 25, 1, 200) * 1024 * 1024)
MAX_UPLOAD_FILES = 20

# ---------- Google sign-in and Drive ----------

GOOGLE_CLIENT_ID = _first("GDRIVE_WEB_CLIENT_ID", "GDRIVE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = _first("GOOGLE_WEB_CLIENT_SECRET", "GDRIVE_WEB_CLIENT_SECRET", "GDRIVE_CLIENT_SECRET")
GOOGLE_REDIRECT_URI = _text("GOOGLE_REDIRECT_URI")
GOOGLE_SIGN_IN_ENABLED = bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)

# Optional master Drive: holds the /shared registry, and the workspace when sign-in is not configured.
GDRIVE_REFRESH_TOKEN = _text("GDRIVE_REFRESH_TOKEN")
GDRIVE_ROOT_FOLDER_ID = _text("GDRIVE_ROOT_FOLDER_ID")
GDRIVE_ROOT_FOLDER_NAME = _text("GDRIVE_ROOT_FOLDER_NAME", "inventory-manager")
MASTER_DRIVE_ENABLED = (
    GOOGLE_SIGN_IN_ENABLED and bool(GDRIVE_REFRESH_TOKEN) and _text("STORAGE_MODE", "auto").lower() != "local_temp"
)

# ---------- Sync ----------

# Write-through: a change is confirmed only once it is stored in Drive. Needed where local disk is temporary.
SYNC_WRITE_THROUGH = _flag("SYNC_WRITE_THROUGH", IS_VERCEL)
SYNC_INTERVAL_SEC = _number("SYNC_INTERVAL_SEC", 2.0, 0.5, 300)
REMOTE_CHECK_INTERVAL_SEC = _number("REMOTE_CHECK_INTERVAL_SEC", 20.0, 1, 3600)
COMPACT_EVERY_N_EVENTS = int(_number("COMPACT_EVERY_N_EVENTS", 15, 1, 500))
EVENT_RETENTION_HOURS = _number("EVENT_RETENTION_HOURS", 48, 1, 720)
BACKUPS_TO_KEEP = int(_number("BACKUPS_TO_KEEP", 14, 1, 90))

# ---------- Sessions ----------

SESSION_SECRET = _first("SESSION_SECRET", "APP_PASSCODE")

# Only without sign-in: names, besides this computer's own, under which the app may be opened.
ALLOWED_HOSTS = {host.strip().lower() for host in _text("ALLOWED_HOSTS").split(",") if host.strip()}

# ---------- AI extraction ----------

GEMINI_API_KEY = _text("GEMINI_API_KEY")
GEMINI_MODELS = [
    model.strip()
    for model in _text("GEMINI_MODELS", "gemini-3.5-flash-lite,gemini-flash-lite-latest,gemini-3.8-flash").split(",")
    if model.strip()
]
AI_TIME_BUDGET_SEC = _number("AI_TIME_BUDGET_SEC", 45, 5, 280)  # Vercel stops a request after 60 seconds
AI_REQUESTS_PER_MINUTE = int(_number("AI_REQUESTS_PER_MINUTE", 12, 1, 600))

# OpenAI is off by default and has a hard lifetime ceiling below $1.
ENABLE_OPENAI_FALLBACK = _flag("ENABLE_OPENAI_FALLBACK", False)
OPENAI_API_KEY = _text("OPENAI_API_KEY")
OPENAI_MODEL = _text("OPENAI_MODEL", "gpt-4o-mini")
OPENAI_LIFETIME_BUDGET_USD = _number("OPENAI_LIFETIME_BUDGET_USD", 0.80, 0.0, 0.90)
