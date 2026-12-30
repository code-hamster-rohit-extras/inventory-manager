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

## 2. Connect Your Personal 15 GB Google Drive (One-Time)
1. Go to [Google Cloud Console](https://console.cloud.google.com/) → create a project → enable **Google Drive API**.
2. **OAuth consent screen** → External → add your Gmail as test user.
   - **Important:** Click **Publish app** ("In production") so Google does **not** expire your refresh token every 7 days!
3. **Credentials** → Create **OAuth client ID** → Application type: **Desktop app**.
4. Run:
   ```powershell
   .venv\Scripts\python.exe scripts\setup_gdrive_oauth.py
   ```
5. Approve in your browser, then paste the printed `GDRIVE_*` lines into `.env` (and Vercel Environment Variables when deploying).

## 3. Deploy 24/7 Free on Vercel (Fast Wake-Up, No Laptop Needed)
1. Push this repo to a **private GitHub repo** (`.env` and `temp_cache/` are already gitignored!).
2. Import the repo into [Vercel](https://vercel.com/) — it automatically uses `vercel.json` + `api/index.py` (uses `/tmp/inventory_cache`, client-side JPEG compression to stay under the 4.5 MB limit, and **synchronous write-through to Google Drive** so serverless freezes never drop bills or photos!).
3. Add these Environment Variables in Vercel Project Settings:
   - `STORAGE_MODE=gdrive`
   - `GEMINI_API_KEY`
   - `GEMINI_MODELS=gemini-3.5-flash-lite,gemini-flash-lite-latest,gemini-3.8-flash`
   - `ENABLE_OPENAI_FALLBACK=false`
   - `OPENAI_LIFETIME_BUDGET_USD=0.80`
   - `GDRIVE_CLIENT_ID`, `GDRIVE_CLIENT_SECRET`, `GDRIVE_REFRESH_TOKEN`, `GDRIVE_ROOT_FOLDER_ID`
   - `APP_PASSCODE` (strongly recommended!) & a random `SESSION_SECRET`
4. Open your `https://<your-app>.vercel.app` URL on your phone → **Add to Home Screen**.
   - `/privacy` is built in automatically to satisfy Google Cloud's OAuth Branding page!
