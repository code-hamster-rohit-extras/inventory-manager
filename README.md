# Inventory Manager (Stocks & Invoices)

Multi-tenant, mobile-first **FastAPI + HTML/CSS/JS** PWA (**Company → Stockist → Party** billing) — reads & writes run against fast per-workspace in-memory + temp-cache stores synced to structured **Google Drive** folders (zero SQLite).

## Key Features
- **Company → Stockist Intake:** Mixed phone photos (Gemini Vision OCR) or manual entry; Product → Batch/Expiry/Price/Origin lot tracking.
- **Stockist → Party Estimated Bills:** `Qty`, **`Bonus %`**, **`MRP`**, **`PTR`**, `Disc %`, `GST %` with live net payable & PDF titled **`ESTIMATED BILL`**.
- **Installment Payment Ledger:** Append-only partial payments with running paid/due balance and auditable reversals.
- **Modifiable Bills + Modification Log:** Edit any bill atomically (auto-reconciles lot stock deltas, bumps `Rev #N`, logs exact before/after diff).
- **Multi-User Distribution:** Independent **Sign Up / Sign In** accounts (`scrypt` + stateless HMAC cookies, `<0.05 ms` verification). Each business gets its own isolated workspace; owners share a **Staff Invite Code** to invite teammates.

## Google Drive Layout (`inventory-manager/`)
- `bills/YYYY-MM/EB-YYYY-XXXX_Party.pdf` — Primary workspace **`ESTIMATED BILL`** PDFs
- `intake_photos/YYYY-MM/Company_BillNo_xxxx/photo_1.jpg` — Primary workspace bill/slip/box photos
- `_system/users.json` — Multi-user accounts & workspace registry
- `_system/state.json` — Compacted state + cached Drive folder IDs
- `_system/events/` & `_system/staging/` — Append-only event log & auto-cleaned staging
- `tenants/<workspace_id>/...` — Isolated Drive subtree for every additional business workspace

## 1. Local Quick Start (Windows)
Double-click `run.bat` and open `http://127.0.0.1:8000` (without Drive credentials, it automatically runs in `local_temp` mode using `temp_cache/`).

## 2. Connect Your Single Google "Web Application" OAuth Client (One-Time)
1. Go to [Google Cloud Console](https://console.cloud.google.com/) → enable **Google Drive API**.
2. **OAuth consent screen** → External → add scope `drive.file` → **Publish app** ("In production") so tokens never expire every 7 days.
3. **Clients / Credentials** → Create **ONE** OAuth Client ID of type **`Web application`** with authorized redirect URIs:
   - `https://inventory-manager-ebon-pi.vercel.app/api/auth/google/callback`
   - `http://127.0.0.1:8000/api/auth/google/callback`
4. Run `.venv\Scripts\python.exe scripts\setup_gdrive_oauth.py` once (uses the same Web client) to generate `GDRIVE_REFRESH_TOKEN` & `GDRIVE_ROOT_FOLDER_ID` for the master `/shared` visibility registry.
5. Set in **Vercel Environment Variables** (and `.env`): `GDRIVE_WEB_CLIENT_ID`, `GOOGLE_WEB_CLIENT_SECRET`, `GDRIVE_REFRESH_TOKEN`, `GDRIVE_ROOT_FOLDER_ID`, `GEMINI_API_KEY`, `SESSION_SECRET`.

## 3. Deploy 24/7 Free on Vercel (Pinned to Mumbai `bom1`)
Push to a **private GitHub repo** (`.env` and `temp_cache/` are gitignored) and import into [Vercel](https://vercel.com/). Open `/shared` for opt-in view-only workspace sharing (completely separate from `/`).
