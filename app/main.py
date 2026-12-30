"""FastAPI backend powered by fast temp cache + Google Drive event log (zero SQLite)."""
from __future__ import annotations

import hashlib
import hmac
import mimetypes
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .ai_extractor import extract_bill_from_images
from .config import (
    APP_PASSCODE,
    BASE_DIR,
    BILLS_DIR,
    ENABLE_OPENAI_FALLBACK,
    GEMINI_API_KEY,
    GEMINI_MODELS,
    IS_VERCEL,
    OPENAI_LIFETIME_BUDGET_USD,
    OPENAI_MODEL,
    SESSION_SECRET,
    SYNC_WRITE_THROUGH,
    UPLOADS_DIR,
)
from .pdf_service import (
    generate_estimated_bill_pdf,
    generate_inventory_csv,
    generate_inventory_snapshot_html,
    generate_inventory_snapshot_pdf,
    generate_sale_register_csv,
)
from .store import DRIVE_BILLS_DIR, DRIVE_PHOTOS_DIR, DRIVE_STAGING_DIR, slugify_name, store

STATIC_DIR = BASE_DIR / "static"
STAGING_DIR = UPLOADS_DIR / "_staging"
STAGING_DIR.mkdir(parents=True, exist_ok=True)
SESSION_COOKIE = "inv_session"


def _session_token() -> str:
    secret = (SESSION_SECRET or APP_PASSCODE or "local-dev").encode("utf-8")
    return hmac.new(secret, b"inventory-manager-session-v1", hashlib.sha256).hexdigest()


def _is_authenticated(request: Request) -> bool:
    if not APP_PASSCODE:
        return True
    tok = request.cookies.get(SESSION_COOKIE, "")
    return hmac.compare_digest(tok, _session_token())


@asynccontextmanager
async def lifespan(_app: FastAPI):
    store.init()
    try:
        yield
    finally:
        store.shutdown()


app = FastAPI(title="Inventory Manager (Stocks & Invoices)", version="2.0.0", lifespan=lifespan)


@app.middleware("http")
async def passcode_guard(request: Request, call_next):
    path = request.url.path
    # Ensure store is initialized even on serverless platforms that skip lifespan hooks
    if path.startswith("/api/") and path not in ("/api/auth/status", "/api/auth/login", "/api/auth/logout"):
        store.ensure_ready(check_remote=(request.method == "GET" and path != "/api/sync/status"))
    # Public endpoints needed to load shell, privacy policy, login, and health ping
    if not APP_PASSCODE or path in ("/", "/privacy", "/api/health", "/api/auth/status", "/api/auth/login", "/api/auth/logout") or path.startswith("/static/"):
        return await call_next(request)
    if not _is_authenticated(request):
        return JSONResponse(
            {"detail": "Passcode required. Please unlock first."},
            status_code=401,
            headers={"X-Seen-Path": path},
        )
    return await call_next(request)


# ---------- Pydantic Request Models ----------

class LoginIn(BaseModel):
    passcode: str


class IntakeItemIn(BaseModel):
    product_name: str
    manufacturer: str = ""
    hsn_code: str = ""
    pack_size: str = ""
    batch_no: str = ""
    expiry_date: str = ""
    qty: float = 0
    free_qty: float = 0
    mrp: float = 0
    purchase_rate: float = 0
    sale_rate: float = 0
    discount_pct: float = 0
    gst_pct: float = 0
    line_total: float = 0
    matched_product_id: int | None = None
    extra_fields: dict[str, Any] = Field(default_factory=dict)


class IntakeCommitIn(BaseModel):
    company_name: str = ""
    party_name: str
    bill_no: str = ""
    bill_date: str = ""
    document_type: str = "mixed"
    entry_mode: str = "MANUAL"
    ai_provider: str = ""
    ai_model: str = ""
    subtotal: float = 0
    discount_total: float = 0
    tax_total: float = 0
    grand_total: float = 0
    notes: str = ""
    raw_ai_json: str = ""
    extra_fields: dict[str, Any] = Field(default_factory=dict)
    staging_tokens: list[str] = Field(default_factory=list)
    items: list[IntakeItemIn]


class AdjustStockIn(BaseModel):
    qty_delta: float
    reason: str


class SaleItemIn(BaseModel):
    lot_id: int
    qty: float
    rate: float | None = None
    discount_pct: float = 0
    gst_pct: float = 0


class SaleBillIn(BaseModel):
    party_id: int | None = None
    party_name: str = ""
    doctor_id: int | None = None
    doctor_name: str = ""
    doctor_clinic: str = ""
    doctor_phone: str = ""
    bill_date: str = ""
    amount_paid: float = 0
    notes: str = ""
    items: list[SaleItemIn]


class PaymentUpdateIn(BaseModel):
    amount_paid: float
    payment_notes: str = ""


class VoidBillIn(BaseModel):
    reason: str = "Voided by user"


class SettingsUpdateIn(BaseModel):
    business_name: str | None = None
    business_address: str | None = None
    business_phone: str | None = None
    payment_footer: str | None = None


# ---------- Helpers ----------

def _safe_filename(name: str) -> str:
    keep = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in (name or "upload.jpg"))
    return keep[:80] or "upload.jpg"


def _stage_file(content: bytes, orig_name: str, content_type: str) -> dict[str, Any]:
    token = f"{uuid.uuid4().hex}_{_safe_filename(orig_name)}"
    dest = STAGING_DIR / token
    dest.write_bytes(content)
    # On serverless (Vercel), mirror staged photo to _system/staging/ (overwrite=False skips find_file!)
    if store.write_through and store.drive is not None:
        store.drive.upload_bytes(token, DRIVE_STAGING_DIR, content, content_type or "image/jpeg", overwrite=False)
    return {
        "token": token,
        "original_filename": orig_name or "photo.jpg",
        "content_type": content_type or "image/jpeg",
        "size_bytes": len(content),
        "preview_url": f"/api/staging/{token}",
    }


def _promote_staged_images(tokens: list[str], company_name: str, bill_no: str, bill_date: str) -> list[dict[str, Any]]:
    import re
    from datetime import date as _date

    month = bill_date[:7] if re.match(r"^\d{4}-\d{2}", bill_date or "") else _date.today().strftime("%Y-%m")
    # Human-readable folder: intake_photos/2026-12/AlphaPharma_INV-123_a1b2/photo_1.jpg
    folder_label = f"{slugify_name(company_name, 20)}_{slugify_name(bill_no or 'NoBill', 16)}_{uuid.uuid4().hex[:4]}"
    rel_folder = f"{month}/{folder_label}"
    target_dir = UPLOADS_DIR / rel_folder
    promoted: list[dict[str, Any]] = []
    for idx, tok in enumerate(tokens, start=1):
        safe_tok = Path(tok).name
        src = STAGING_DIR / safe_tok
        if not src.exists():
            fetched = store.fetch_remote_file_to_cache(src, DRIVE_STAGING_DIR, safe_tok)
            if not fetched:
                continue
        target_dir.mkdir(parents=True, exist_ok=True)
        ext = Path(safe_tok).suffix.lower() or ".jpg"
        clean_name = f"photo_{idx}{ext}"
        dest = target_dir / clean_name
        src.replace(dest)
        ctype = mimetypes.guess_type(dest.name)[0] or "image/jpeg"
        promoted.append(
            {
                "original_filename": safe_tok.split("_", 1)[-1] if "_" in safe_tok else clean_name,
                "stored_rel_path": f"{rel_folder}/{clean_name}",
                "content_type": ctype,
                "size_bytes": dest.stat().st_size,
                "staging_token": safe_tok,
            }
        )
    return promoted


# ---------- Optional Single-User Passcode Auth ----------

@app.get("/api/auth/status")
def auth_status(request: Request) -> dict[str, Any]:
    return {"passcode_enabled": bool(APP_PASSCODE), "authenticated": _is_authenticated(request)}


@app.post("/api/auth/login")
def auth_login(payload: LoginIn, response: Response) -> dict[str, Any]:
    if not APP_PASSCODE:
        return {"ok": True}
    if not hmac.compare_digest(payload.passcode.strip(), APP_PASSCODE):
        raise HTTPException(status_code=401, detail="Wrong passcode.")
    response.set_cookie(
        SESSION_COOKIE,
        _session_token(),
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 30,
    )
    return {"ok": True}


@app.post("/api/auth/logout")
def auth_logout(response: Response) -> dict[str, Any]:
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


# ---------- Sync & Health ----------

@app.get("/api/health")
def health() -> dict[str, Any]:
    ai_stats = store.get_ai_spend_summary()
    bills_summary = store.list_sale_bills()["summary"]
    return {
        "status": "ok",
        "runtime": "vercel-serverless" if IS_VERCEL else "standard",
        "sync_write_through": SYNC_WRITE_THROUGH,
        "storage": store.get_sync_status(),
        "ai": {
            "gemini_configured": bool(GEMINI_API_KEY),
            "gemini_models": GEMINI_MODELS,
            "openai_fallback_enabled": ENABLE_OPENAI_FALLBACK,
            "openai_model": OPENAI_MODEL,
            "openai_lifetime_cap_usd": OPENAI_LIFETIME_BUDGET_USD,
            "openai_spent_usd": ai_stats["openai_spent_usd"],
            "usage_by_provider": ai_stats["by_provider"],
        },
        "stats": {
            "active_products": store.get_active_product_count(),
            "sales_count": bills_summary["count"],
            "total_billed": bills_summary["total_billed"],
            "total_due": bills_summary["total_due"],
        },
    }


@app.get("/api/sync/status")
def api_sync_status() -> dict[str, Any]:
    return store.get_sync_status()


@app.post("/api/sync/now")
def api_sync_now(compact: bool = Query(default=True)) -> dict[str, Any]:
    if not store.drive:
        return {"ok": True, "message": "Google Drive not configured yet (running in local temp cache mode).", "sync": store.get_sync_status()}
    try:
        store.sync_now(force_compact=compact)
        return {"ok": True, "sync": store.get_sync_status()}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Drive sync failed: {exc}")


@app.get("/api/meta")
def meta() -> dict[str, Any]:
    return store.get_meta()


@app.put("/api/settings")
def api_update_settings(payload: SettingsUpdateIn) -> dict[str, str]:
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    return store.update_settings(updates)


# ---------- Staging & Archived Photos (with transparent Drive restore) ----------

@app.get("/api/staging/{token}")
def serve_staged_image(token: str) -> FileResponse:
    safe_tok = Path(token).name
    path = STAGING_DIR / safe_tok
    if not path.exists():
        fetched = store.fetch_remote_file_to_cache(path, DRIVE_STAGING_DIR, safe_tok)
        if not fetched:
            raise HTTPException(status_code=404, detail="Staged image not found")
    return FileResponse(str(path))


@app.get("/api/uploads/{rel_path:path}")
def serve_uploaded_image(rel_path: str) -> FileResponse:
    clean_rel = rel_path.replace("\\", "/")
    resolved = (UPLOADS_DIR / clean_rel).resolve()
    if UPLOADS_DIR.resolve() not in resolved.parents:
        raise HTTPException(status_code=400, detail="Invalid path")
    if not resolved.exists():
        remote_folder = f"{DRIVE_PHOTOS_DIR}/{clean_rel.rsplit('/', 1)[0]}" if "/" in clean_rel else DRIVE_PHOTOS_DIR
        remote_name = clean_rel.rsplit("/", 1)[-1]
        fetched = store.fetch_remote_file_to_cache(resolved, remote_folder, remote_name)
        if not fetched:
            raise HTTPException(status_code=404, detail="Image not found in cache or Google Drive")
    return FileResponse(str(resolved))


# ---------- Flow A: Company -> Party Intake ----------

@app.post("/api/intake/extract")
async def intake_extract(files: list[UploadFile] = File(...)) -> dict[str, Any]:
    if not files:
        raise HTTPException(status_code=400, detail="Please upload at least one image.")
    raw_items: list[tuple[bytes, str, str]] = []
    raw_bytes_list: list[bytes] = []
    for f in files:
        data = await f.read()
        if not data:
            continue
        raw_items.append((data, f.filename or "photo.jpg", f.content_type or "image/jpeg"))
        raw_bytes_list.append(data)
    if not raw_bytes_list:
        raise HTTPException(status_code=400, detail="Uploaded files were empty.")

    # Run Gemini OCR and Drive staging IN PARALLEL for much faster response!
    from concurrent.futures import ThreadPoolExecutor

    if store.write_through and store.drive is not None:
        store.drive.ensure_folder_path(DRIVE_STAGING_DIR)
    with ThreadPoolExecutor(max_workers=4) as pool:
        ocr_fut = pool.submit(extract_bill_from_images, raw_bytes_list)
        stage_futs = [pool.submit(_stage_file, d, n, ct) for d, n, ct in raw_items]
        try:
            extracted = ocr_fut.result()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        staged = [fut.result() for fut in stage_futs]

    duplicates = store.check_duplicate_source_doc(
        extracted.get("company_name", ""),
        extracted.get("bill_no", ""),
        extracted.get("bill_date", ""),
    )
    return {"extracted": extracted, "staged_images": staged, "duplicates": duplicates}


@app.post("/api/intake/commit")
def intake_commit(payload: IntakeCommitIn) -> dict[str, Any]:
    promoted_images = _promote_staged_images(
        payload.staging_tokens, payload.company_name, payload.bill_no, payload.bill_date
    )
    try:
        res = store.commit_intake(payload.model_dump(), images_meta=promoted_images)
        res["sync"] = store.get_sync_status()
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/intake/documents")
def list_source_documents() -> list[dict[str, Any]]:
    return store.list_source_documents()


@app.get("/api/intake/documents/{doc_id}")
def get_source_document(doc_id: int) -> dict[str, Any]:
    doc = store.get_source_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Source document not found")
    return doc


# ---------- Inventory (Product Heading -> Lots) & Traceability ----------

@app.get("/api/inventory")
def api_inventory(
    party_id: int | None = Query(default=None),
    search: str = Query(default=""),
    include_zero: bool = Query(default=False),
) -> list[dict[str, Any]]:
    return store.list_grouped_inventory(party_id=party_id, search=search, include_zero=include_zero)


@app.get("/api/lots/{lot_id}/trace")
def api_lot_trace(lot_id: int) -> dict[str, Any]:
    trace = store.get_lot_trace(lot_id)
    if not trace:
        raise HTTPException(status_code=404, detail="Lot not found")
    return trace


@app.post("/api/lots/{lot_id}/adjust")
def api_adjust_lot(lot_id: int, payload: AdjustStockIn) -> dict[str, Any]:
    try:
        res = store.adjust_lot_stock(lot_id, payload.qty_delta, payload.reason)
        res["sync"] = store.get_sync_status()
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/snapshot")
def api_snapshot(
    fmt: str = Query(default="html", pattern="^(html|pdf|csv)$"),
    party_id: int | None = Query(default=None),
) -> Response:
    groups = store.list_grouped_inventory(party_id=party_id, include_zero=False)
    settings = store.get_settings()
    party_label = "All Parties"
    if party_id:
        for p in store.get_meta()["parties"]:
            if int(p["party_id"]) == int(party_id):
                party_label = p["name"]
                break
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    if fmt == "html":
        return HTMLResponse(
            content=generate_inventory_snapshot_html(groups, settings, party_label),
            headers={"Content-Disposition": f'attachment; filename="inventory_snapshot_{stamp}.html"'},
        )
    if fmt == "pdf":
        return Response(
            content=generate_inventory_snapshot_pdf(groups, settings, party_label),
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="inventory_snapshot_{stamp}.pdf"'},
        )
    return Response(
        content=generate_inventory_csv(groups),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="inventory_snapshot_{stamp}.csv"'},
    )


# ---------- Flow B: Party -> Sale & Estimated Bills ----------

@app.post("/api/sales")
def api_create_sale(payload: SaleBillIn) -> dict[str, Any]:
    try:
        bill = store.create_sale_bill(payload.model_dump())
        settings = store.get_settings()
        pdf_path = generate_estimated_bill_pdf(bill, settings)
        # Upload event JSON + PDF together in ONE parallel Drive batch (no separate sale_pdf_updated event!)
        store.queue_bill_pdf_and_flush(bill, pdf_path, overwrite=False)
        bill["sync"] = store.get_sync_status()
        return bill
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/sales")
def api_list_sales(
    party_id: int | None = Query(default=None),
    doctor_id: int | None = Query(default=None),
    status: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    search: str = Query(default=""),
) -> dict[str, Any]:
    return store.list_sale_bills(party_id, doctor_id, status, date_from, date_to, search)


@app.get("/api/sales/export/csv")
def api_export_sales_csv(
    party_id: int | None = Query(default=None),
    doctor_id: int | None = Query(default=None),
    status: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    search: str = Query(default=""),
) -> Response:
    res = store.list_sale_bills(party_id, doctor_id, status, date_from, date_to, search)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    return Response(
        content=generate_sale_register_csv(res["bills"]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="sale_register_{stamp}.csv"'},
    )


@app.get("/api/sales/{bill_id}")
def api_get_sale(bill_id: int) -> dict[str, Any]:
    bill = store.get_sale_bill(bill_id)
    if not bill:
        raise HTTPException(status_code=404, detail="Estimated Bill not found")
    return bill


@app.get("/api/sales/{bill_id}/pdf")
def api_sale_pdf(bill_id: int) -> FileResponse:
    bill = store.get_sale_bill(bill_id)
    if not bill:
        raise HTTPException(status_code=404, detail="Estimated Bill not found")
    rel = (bill.get("pdf_rel_path") or f"{bill['bill_number']}.pdf").replace("\\", "/")
    pdf_path = BILLS_DIR / rel
    if not pdf_path.exists():
        remote_folder = f"{DRIVE_BILLS_DIR}/{rel.rsplit('/', 1)[0]}" if "/" in rel else DRIVE_BILLS_DIR
        remote_name = rel.rsplit("/", 1)[-1]
        fetched = store.fetch_remote_file_to_cache(pdf_path, remote_folder, remote_name)
        if not fetched:
            settings = store.get_settings()
            pdf_path = generate_estimated_bill_pdf(bill, settings, out_path=pdf_path)
    return FileResponse(
        str(pdf_path),
        media_type="application/pdf",
        filename=f"{bill['bill_number']}_ESTIMATED_BILL.pdf",
    )


@app.patch("/api/sales/{bill_id}/payment")
def api_update_payment(bill_id: int, payload: PaymentUpdateIn) -> dict[str, Any]:
    try:
        bill = store.update_bill_payment(bill_id, payload.amount_paid, payload.payment_notes)
        bill["sync"] = store.get_sync_status()
        return bill
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/sales/{bill_id}/void")
def api_void_bill(bill_id: int, payload: VoidBillIn) -> dict[str, Any]:
    try:
        bill = store.void_sale_bill(bill_id, payload.reason)
        settings = store.get_settings()
        pdf_path = generate_estimated_bill_pdf(bill, settings)
        store.set_sale_pdf(bill["bill_id"], pdf_path)
        bill["sync"] = store.get_sync_status()
        return bill
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---------- Frontend SPA ----------

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/privacy", response_class=HTMLResponse)
def privacy_page() -> HTMLResponse:
    return HTMLResponse(
        """<!doctype html><html lang="en"><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>Privacy Policy — Inventory Manager</title>
        <style>body{font-family:system-ui,sans-serif;max-width:680px;margin:40px auto;padding:0 16px;line-height:1.6;color:#0f172a}</style>
        </head><body><h1>Privacy Policy — Inventory Manager</h1>
        <p>This is a private, single-user inventory and billing web application.</p>
        <p>Google Drive access uses the restricted <code>drive.file</code> scope solely to store and retrieve inventory records, bill photos, and Estimated Bill PDFs created by this app inside the owner's own Google Drive folder. No data is sold or shared with third parties.</p>
        <p>Invoice photos submitted for OCR extraction are sent to the configured AI provider (Google Gemini API) solely to extract structured line items for the owner's review.</p>
        </body></html>"""
    )


@app.get("/")
def index() -> FileResponse:
    idx = STATIC_DIR / "index.html"
    if not idx.exists():
        raise HTTPException(status_code=500, detail=f"Missing static/index.html at {idx}")
    return FileResponse(str(idx))


class _VercelPathRestoreMiddleware:
    """Restore original request path from internal __path param injected by vercel.json rewrite."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            from urllib.parse import parse_qsl, unquote, urlencode

            raw_qs = scope.get("query_string", b"").decode("latin-1")
            if "__path=" in raw_qs:
                pairs = parse_qsl(raw_qs, keep_blank_values=True)
                real_path: str | None = None
                kept: list[tuple[str, str]] = []
                for k, v in pairs:
                    if k == "__path" and real_path is None:
                        real_path = unquote(v)
                    else:
                        kept.append((k, v))
                if real_path is not None:
                    if not real_path.startswith("/"):
                        real_path = "/" + real_path
                    scope = dict(scope)
                    scope["path"] = real_path
                    scope["raw_path"] = real_path.encode("utf-8")
                    scope["query_string"] = urlencode(kept).encode("latin-1")
        await self.inner(scope, receive, send)


# Must run outermost (before passcode_guard and router)
app.add_middleware(_VercelPathRestoreMiddleware)
