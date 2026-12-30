"""Application configuration loaded from environment (.env / Vercel env vars)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _as_float(value: str | None, default: float) -> float:
    if value is None or not value.strip():
        return default
    try:
        return float(value.strip())
    except ValueError:
        return default


# Detect Vercel / read-only serverless environment (filesystem is read-only except /tmp)
IS_VERCEL = (
    _as_bool(os.getenv("VERCEL"), False)
    or bool(os.getenv("VERCEL_ENV"))
    or not os.access(BASE_DIR, os.W_OK)
)

# Force /tmp/inventory_cache on serverless/read-only hosts even if APP_CACHE_DIR=temp_cache was pasted into Vercel env vars.
if IS_VERCEL:
    APP_CACHE_DIR = Path("/tmp/inventory_cache")
else:
    APP_CACHE_DIR = Path(os.getenv("APP_CACHE_DIR", "temp_cache"))
    if not APP_CACHE_DIR.is_absolute():
        APP_CACHE_DIR = BASE_DIR / APP_CACHE_DIR

UPLOADS_DIR = APP_CACHE_DIR / "uploads"
BILLS_DIR = APP_CACHE_DIR / "bills"
EVENTS_CACHE_DIR = APP_CACHE_DIR / "events_pending"
STATE_CACHE_FILE = APP_CACHE_DIR / "state_cache.json"
PENDING_FILES_MANIFEST = APP_CACHE_DIR / "pending_uploads.json"

for _folder in (APP_CACHE_DIR, UPLOADS_DIR, BILLS_DIR, EVENTS_CACHE_DIR):
    _folder.mkdir(parents=True, exist_ok=True)

DEFAULT_BUSINESS_NAME = os.getenv("DEFAULT_BUSINESS_NAME", "Medical Stock & Supply").strip()

# Single unified Google OAuth2 "Web application" client used everywhere:
#   - Per-user "Continue with Google" (each user connects their own 15 GB Google Drive)
#   - Optional master Drive registry (`_system/sharing.json` via GDRIVE_REFRESH_TOKEN)
GDRIVE_WEB_CLIENT_ID = (
    os.getenv("GDRIVE_WEB_CLIENT_ID", "").strip()
    or os.getenv("GDRIVE_CLIENT_ID", "").strip()
)
GDRIVE_WEB_CLIENT_SECRET = (
    os.getenv("GOOGLE_WEB_CLIENT_SECRET", "").strip()
    or os.getenv("GDRIVE_WEB_CLIENT_SECRET", "").strip()
    or os.getenv("GDRIVE_CLIENT_SECRET", "").strip()
)
GOOGLE_REDIRECT_URI = os.getenv("GOOGLE_REDIRECT_URI", "").strip()

# Aliases kept so internal master Drive client reuses the exact same Web OAuth client
GDRIVE_CLIENT_ID = GDRIVE_WEB_CLIENT_ID
GDRIVE_CLIENT_SECRET = GDRIVE_WEB_CLIENT_SECRET
GDRIVE_REFRESH_TOKEN = os.getenv("GDRIVE_REFRESH_TOKEN", "").strip()
GDRIVE_ROOT_FOLDER_ID = os.getenv("GDRIVE_ROOT_FOLDER_ID", "").strip()
GDRIVE_ROOT_FOLDER_NAME = os.getenv("GDRIVE_ROOT_FOLDER_NAME", "inventory-manager").strip()

_requested_mode = os.getenv("STORAGE_MODE", "auto").strip().lower()
GDRIVE_CONFIGURED = bool(GDRIVE_WEB_CLIENT_ID and GDRIVE_WEB_CLIENT_SECRET and GDRIVE_REFRESH_TOKEN)
if _requested_mode == "gdrive":
    STORAGE_MODE = "gdrive"
elif _requested_mode == "local_temp":
    STORAGE_MODE = "local_temp"
else:
    STORAGE_MODE = "gdrive" if GDRIVE_CONFIGURED else "local_temp"

# On Vercel serverless, background threads get frozen immediately after HTTP response returns.
# Force synchronous write-through to Google Drive so zero bills/photos are ever dropped!
SYNC_WRITE_THROUGH = _as_bool(os.getenv("SYNC_WRITE_THROUGH"), IS_VERCEL)

# Compact event log into _system/state.json every N events
COMPACT_EVERY_N_EVENTS = int(os.getenv("COMPACT_EVERY_N_EVENTS", "15"))
SYNC_INTERVAL_SEC = float(os.getenv("SYNC_INTERVAL_SEC", "2.0"))
REMOTE_CHECK_INTERVAL_SEC = float(os.getenv("REMOTE_CHECK_INTERVAL_SEC", "60.0"))

# Optional legacy passcode (also lets owner claim the existing "default" workspace during transition)
APP_PASSCODE = os.getenv("APP_PASSCODE", "").strip()
SESSION_SECRET = os.getenv("SESSION_SECRET", "").strip()
ALLOW_SIGNUP = _as_bool(os.getenv("ALLOW_SIGNUP"), True)

# Gemini primary free-tier settings
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODELS = [
    m.strip()
    for m in os.getenv(
        "GEMINI_MODELS",
        "gemini-3.5-flash-lite,gemini-flash-lite-latest,gemini-3.8-flash",
    ).split(",")
    if m.strip()
]

# OpenAI strictly OFF by default with hard lifetime spend ceiling under $1.00
ENABLE_OPENAI_FALLBACK = _as_bool(os.getenv("ENABLE_OPENAI_FALLBACK"), False)
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
OPENAI_LIFETIME_BUDGET_USD = min(
    max(_as_float(os.getenv("OPENAI_LIFETIME_BUDGET_USD"), 0.80), 0.0),
    0.90,
)
