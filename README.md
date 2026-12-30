# Inventory Manager (Stocks & Invoices)

Mobile-first **FastAPI + HTML/CSS/JS** PWA with **zero SQLite** — reads & writes happen instantly against an in-memory + `temp_cache/` store, while a background sync worker pushes immutable event JSON logs, compacted snapshots, bill photos, and **`ESTIMATED BILL`** PDFs to your **15 GB Google Drive**.

## Google Drive Layout (`inventory-manager/`)
- `bills/YYYY-MM/EB-YYYY-XXXX_Doctor.pdf` — Generated **`ESTIMATED BILL`** PDFs
- `intake_photos/YYYY-MM/Company_BillNo_xxxx/photo_1.jpg` — Original bills, handwritten slips & product boxes
- `_system/state.json` — Compacted state + cached Drive folder IDs for fast cold starts
- `_system/events/` — Immutable append-only events (auto-compacted every 15 events or on **Sync Now**)
- `_system/staging/` — Temporary cross-instance upload staging (auto-deleted on commit)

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
