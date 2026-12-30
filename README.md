# Inventory Manager

Mobile-first FastAPI + HTML/CSS/JS app for stock intake, lot tracking, and estimated billing backed by each user's own Google Drive.

## Features
- **Intake:** Upload bill/slip/pack photos (Gemini Vision OCR) or enter manually.
- **Stock:** Grouped by product with separate lots per batch, expiry, and price, plus backward/forward trace.
- **New Bill:** Stockist to Party bills with `Qty`, `Bonus %`, `MRP`, `PTR`, `Disc %`, `GST %`, PDF download, and WhatsApp sharing.
- **Register:** Partial payment ledger with reversals, bill edits with revision logs, and CSV export.
- **Auth & Sharing:** One-click Google Sign-In (`drive.file`). Optional read-only sharing lives on `/shared`.

## Drive Layout (`inventory-manager/`)
- `bills/YYYY-MM/EB-YYYY-XXXX_Party.pdf`
- `intake_photos/YYYY-MM/Company_BillNo_xxxx/photo_1.jpg`
- `_system/state.json`, `_system/events/`, `_system/staging/`

## Run Locally
Double-click `run.bat` and open `http://127.0.0.1:8000`.

## Google OAuth & Vercel Setup
1. In Google Cloud Console, enable **Google Drive API** and configure a single **Web application** OAuth client with redirect URIs:
   - `https://inventory-manager-ebon-pi.vercel.app/api/auth/google/callback`
   - `http://127.0.0.1:8000/api/auth/google/callback`
2. Publish the consent screen (scope: `drive.file`, non-sensitive) so tokens don't expire every 7 days.
3. Optional (for persistent `/shared` registry across cold starts): run `.venv\Scripts\python.exe scripts\setup_gdrive_oauth.py` once to get `GDRIVE_REFRESH_TOKEN` and `GDRIVE_ROOT_FOLDER_ID`.
4. Set in `.env` / Vercel: `GDRIVE_WEB_CLIENT_ID`, `GOOGLE_WEB_CLIENT_SECRET`, `GEMINI_API_KEY`, `SESSION_SECRET` (and optionally `GDRIVE_REFRESH_TOKEN`, `GDRIVE_ROOT_FOLDER_ID`).
