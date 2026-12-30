<p align="center">
  <img src="docs/banner.png" alt="Inventory Manager — Pharma Stock Intake, Batch/Expiry Tracking & Billing PWA" width="100%">
</p>

<h1 align="center">Inventory Manager</h1>

<p align="center">
  Mobile-first <strong>Progressive Web App</strong> for pharmaceutical stock intake, lot/expiry control, and estimated GST billing — backed by each user's own <strong>Google Drive</strong> with zero SQL server.
</p>

<p align="center">
  <a href="https://inventory-manager-ebon-pi.vercel.app/"><img src="https://img.shields.io/badge/Live_App-Vercel_(bom1)-0d9488?style=for-the-badge&logo=vercel&logoColor=white" alt="Live App"></a>
  <img src="https://img.shields.io/badge/PWA-Installable-0f766e?style=for-the-badge&logo=pwa&logoColor=white" alt="Installable PWA">
  <img src="https://img.shields.io/badge/FastAPI-Python_3.12+-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/Storage-BYO_Google_Drive-4285F4?style=for-the-badge&logo=googledrive&logoColor=white" alt="BYO Google Drive">
  <img src="https://img.shields.io/badge/OCR-Gemini_Flash-8E75B2?style=for-the-badge&logo=googlegemini&logoColor=white" alt="Gemini Vision OCR">
</p>

<p align="center">
  <a href="https://inventory-manager-ebon-pi.vercel.app/">Open App</a> &bull;
  <a href="https://inventory-manager-ebon-pi.vercel.app/shared">Shared View</a> &bull;
  <a href="https://inventory-manager-ebon-pi.vercel.app/privacy">Privacy Policy</a> &bull;
  <a href="#features">Features</a> &bull;
  <a href="#quick-start">Quick Start</a>
</p>

---

## Why Inventory Manager?

Small distributors and stockists often juggle paper bills, WhatsApp orders, mixed batches of the same medicine at different prices or expiries, and partial party payments — without wanting to pay for or maintain a dedicated database server.

**Inventory Manager** solves that with:
- **Zero database hosting:** Every user signs in with Google (`drive.file` scope) and stores their own ledger, bill photos, PDFs, and snapshots inside their own Google Drive.
- **Mobile-first vertical UI:** Designed for one-handed phone use with zero horizontal scrolling on intake, stock, billing, and register screens.
- **Fast write-through event sync:** Reads run in memory; mutations flush atomically to `_system/state.json` and append-only event logs with cross-instance freshness checks (`X-Store-Seq` / `X-Min-Seq`).

---

## Features

| Module | What It Does |
| --- | --- |
| **Multi-Modal Intake** | Upload **photos, PDFs, `.txt`/`.csv`/`.tsv` files, pasted text**, or any combination — extracted via **Gemini Vision OCR** into an editable review sheet — or use the primary **+ Add Manually** flow. |
| **Lot-Level Stock (FEFO)** | Grouped under each product with distinct lots per **batch, expiry date, MRP, and PTR**, plus optional `mfg_date` and `rack_location`. Full backward/forward trace links every unit back to its source bill and attachments. |
| **Write-Offs & Expiry Control** | Soft lot write-offs (`POST /api/lots/{lot_id}/write-off`, full or partial) require a reason code and note, recording immutable `WRITE_OFF` cost/loss movements. Expired lots are **blocked on new bills**, excluded from FEFO suggestions, and tracked separately from sellable stock. |
| **Estimated GST Billing** | Stockist → Party billing with `Qty`, `Bonus %`, `MRP`, `PTR`, `Disc %`, `GST %`, `INTRA` (CGST + SGST) vs `INTER` (IGST) split, slab-wise tax breakup, **DPCO MRP guard** (`PTR ≤ MRP`), downloadable PDF, and one-tap **WhatsApp** share. |
| **Sale Returns / Credit Notes** | Issue `CN-YYYY-XXXX` credit notes (`SALEABLE` returns to the exact lot; `DAMAGED`/`EXPIRED` auto-disposes via write-off), updates `effective_net` and `balance_due`, and locks line-item edits once credited. |
| **Payment Ledger & Register** | Partial installment payment logs with reversals, editable bills with full revision logs, current-month default filter highlighting **Party name**, and CSV export. |
| **Master Catalog** | Manage **Companies → Products**, **Stockists**, and **Parties** (with `GSTIN` and `DL No.`) inside Settings. Searchable dropdowns auto-fill HSN/pack/clinic/WhatsApp while still letting new names auto-create seamlessly. |
| **Analytics Dashboard** | Monthly & cumulative sales vs pending due (inline SVG chart), low/out-of-stock alerts with 90-day burn pace, expiring/expired lot risk values, write-off loss summary, and due parties with WhatsApp reminders. |
| **BYO Drive & Read-Only Sharing** | One-click Google Sign-In keeps every workspace isolated in its own Drive. Optional email-allowlisted **read-only** viewing lives on a separate [`/shared`](https://inventory-manager-ebon-pi.vercel.app/shared) page. |
| **Installable PWA** | Root-scoped service worker (`/sw.js`), full icon set (including maskable & iOS touch icon), app shortcuts (**Intake**, **Stock**, **New Bill**, **Register**), offline fallback screen, and subtle install button. API and OAuth routes remain strictly **network-only**. |
| **Backups & Snapshots** | Shareable HTML/PDF inventory snapshots (separating sellable vs expired stock) plus one-click full JSON backup export from Settings. |

---

## Architecture

```mermaid
flowchart LR
    PWA["Installable PWA<br/>(HTML / CSS / JS + /sw.js)"]
    API["FastAPI Serverless API<br/>(Vercel bom1 - Mumbai)"]
    AI["Gemini Flash<br/>(Vision OCR)"]
    DRV["User's Google Drive<br/>(drive.file scope)"]
    REG["Optional Master Registry<br/>(for /shared allowlists)"]

    PWA -- "Network-only /api/*<br/>X-Min-Seq freshness" --> API
    PWA -. "Shell & offline fallback" .-> PWA
    API -- "Bill photos / PDFs / notes" --> AI
    API -- "state.json + events + PDFs" --> DRV
    API -. "Visibility & viewer emails" .-> REG
```

### Google Drive Layout (`inventory-manager/`)

```text
inventory-manager/
├── bills/YYYY-MM/
│   └── EB-YYYY-XXXX_Party.pdf
├── intake_photos/YYYY-MM/
│   └── Company_BillNo_xxxx/
│       ├── photo_1.jpg
│       ├── doc_1.pdf
│       └── note_1.txt
└── _system/
    ├── state.json          # Compacted workspace snapshot
    ├── events/             # Append-only delta events
    └── staging/            # Temporary pre-commit uploads
```

---

## Install as a PWA

- **Android (Chrome / Edge):** Open the [live app](https://inventory-manager-ebon-pi.vercel.app/), tap the browser menu → **Install app** (or use **Install App** in **Settings → Account** when available). Long-press the home-screen icon for quick shortcuts (**Intake**, **Stock**, **Bill**, **Register**).
- **iOS (Safari):** Tap **Share** → **Add to Home Screen**.
- **Desktop (Chrome / Edge):** Click the install icon in the address bar.

> The service worker caches only the app shell, manifest, icons, and offline fallback page (`static/offline.html`). All `/api/*` and `/api/auth/google/*` calls always hit the network so stock, bills, and OAuth sessions stay fresh and private.

---

## Quick Start

### 1. Run Locally (Windows)

```powershell
# Copy env template and fill in your credentials
Copy-Item .env.example .env

# Create the virtual environment and install the packages (once)
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt

# Launch FastAPI server via helper script (restart it after changing code, templates or static files)
.\run.bat
```

Open `http://127.0.0.1:8000` (separate read-only sharing page: `http://127.0.0.1:8000/shared`).

### 2. Google OAuth & Vercel Deployment

1. In **Google Cloud Console**, enable the **Google Drive API**.
2. Create a single **Web application** OAuth 2.0 client with authorized redirect URIs:
   - `https://inventory-manager-ebon-pi.vercel.app/api/auth/google/callback`
   - `http://127.0.0.1:8000/api/auth/google/callback`
3. Configure the OAuth consent screen with the non-sensitive `drive.file` scope and **publish** it so refresh tokens do not expire every 7 days.
4. *(Optional)* Run `.venv\Scripts\python.exe scripts\setup_gdrive_oauth.py` once to obtain `GDRIVE_REFRESH_TOKEN` and `GDRIVE_ROOT_FOLDER_ID` for persistent `/shared` workspace discovery across cold starts.
5. Deploy to Vercel (pre-configured for region `bom1` in `vercel.json`) and set the environment variables below.

### Environment Variables

| Variable | Required | Description |
| --- | --- | --- |
| `GDRIVE_WEB_CLIENT_ID` | Yes | Google Web OAuth client ID |
| `GOOGLE_WEB_CLIENT_SECRET` | Yes | Google Web OAuth client secret |
| `SESSION_SECRET` | Recommended | Long random text that signs the session cookies (without it, the Google client secret is used): `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `GEMINI_API_KEY` | Yes (for OCR) | Google AI Studio key for Gemini Vision extraction |
| `GEMINI_MODELS` | Optional | Comma-separated fallback list (defaults to `gemini-3.5-flash-lite,gemini-flash-lite-latest,gemini-3.8-flash`) |
| `ENABLE_OPENAI_FALLBACK` | Optional | Strictly `false` by default; capped at `OPENAI_LIFETIME_BUDGET_USD ≤ 0.90` |
| `GDRIVE_REFRESH_TOKEN` | Optional | Master Drive token for persistent `/shared` registry |
| `GDRIVE_ROOT_FOLDER_ID` | Optional | Root folder ID for the optional master registry |
| `GDRIVE_ROOT_FOLDER_NAME` | Optional | Per-user Drive folder name (default: `inventory-manager`) |
| `APP_TIMEZONE` | Optional | Decides which day it is on bills and for expiry (default: `Asia/Kolkata`) |
| `MAX_UPLOAD_MB` | Optional | Largest upload (default: `25`, on Vercel `4.2`) |
| `AI_REQUESTS_PER_MINUTE`, `AI_TIME_BUDGET_SEC` | Optional | Limits for reading bills with AI (defaults: `12`, `45`) |
| `EVENT_RETENTION_HOURS`, `BACKUPS_TO_KEEP` | Optional | How long merged change files stay in Drive, and how many backups (defaults: `48`, `14`) |
| `ALLOWED_HOSTS` | Optional | Extra host names, separated by commas, for running without Google sign-in |
| `LOG_LEVEL` | Optional | Default: `INFO` |

### Tests

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest tests -n auto   # the browser tests use Edge or Chrome
.venv\Scripts\ruff.exe check app tests scripts
```

The tests use a simulated Google Drive and AI service and block all outside connections.

---

## Tech Stack

- **Backend:** Python, FastAPI, Pydantic, ReportLab (PDF), Pillow, Cryptography, Requests
- **Frontend:** Vanilla HTML5, CSS3 (mobile-first responsive cards, zero horizontal scroll), ES6 JavaScript, Service Worker + Web App Manifest
- **AI / OCR:** Google Gemini API (`google-genai`)
- **Storage & Auth:** Google Drive API (`drive.file`), Google OAuth 2.0 (single Web client)
- **Hosting:** Vercel Serverless Python (`bom1` region)

---

## Scope & Compliance Note

Generated bills are explicitly marked **`ESTIMATED BILL`** with internal pharma-style fields (`GSTIN`, `DL No.`, `HSN`, `Pack`, `Batch`, `Exp`, `MRP`, `PTR`, `Bonus %`, `CGST/SGST` or `IGST` split, DPCO MRP guard, Credit Notes, and lot write-off logs). Direct government portal integrations — **NIC e-Invoicing (IRN), e-Way Bills, GSTR-1/3B filing, digital signatures (DSC), and 21 CFR Part 11 validation** — are intentionally out of scope.
