"""Multi-tenant FastAPI backend (Company -> Stockist -> Party, zero SQLite, Google Drive storage)."""
from __future__ import annotations

import mimetypes
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode

from fastapi import FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .ai_extractor import extract_bill_from_images
from .auth import (
    SESSION_COOKIE,
    SESSION_MAX_AGE,
    AuthRegistry,
    create_session_token,
    verify_session_token,
)
from .config import (
    ALLOW_SIGNUP,
    APP_PASSCODE,
    BASE_DIR,
    ENABLE_OPENAI_FALLBACK,
    GEMINI_API_KEY,
    GEMINI_MODELS,
    IS_VERCEL,
    OPENAI_LIFETIME_BUDGET_USD,
    OPENAI_MODEL,
    SYNC_WRITE_THROUGH,
)
from .pdf_service import (
    generate_estimated_bill_pdf,
    generate_inventory_csv,
    generate_inventory_snapshot_html,
    generate_inventory_snapshot_pdf,
    generate_sale_register_csv,
)
from .store import (
    DRIVE_BILLS_DIR,
    DRIVE_PHOTOS_DIR,
    DRIVE_STAGING_DIR,
    InventoryStore,
    slugify_name,
    tenant_manager,
)

STATIC_DIR = BASE_DIR / "static"
auth_registry = AuthRegistry(drive=tenant_manager.drive, write_through=SYNC_WRITE_THROUGH)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    auth_registry.ensure_loaded()
    try:
        yield
    finally:
        tenant_manager.shutdown_all()


app = FastAPI(title="Inventory Manager (Stocks & Invoices)", version="3.0.0", lifespan=lifespan)


def _get_session(request: Request) -> dict[str, Any] | None:
    tok = request.cookies.get(SESSION_COOKIE, "")
    return verify_session_token(tok)


def _current_user(request: Request) -> dict[str, Any]:
    sess = getattr(request.state, "session", None)
    if sess:
        return sess
    return {"uid": "local", "tid": "default", "uname": "owner", "name": "Owner", "role": "OWNER"}


def _current_store(request: Request, check_remote: bool = False) -> InventoryStore:
    st = getattr(request.state, "store", None)
    if st is not None:
        return st
    sess = _current_user(request)
    st = tenant_manager.get_store(sess["tid"], check_remote=check_remote)
    request.state.store = st
    return st


def _auth_required() -> bool:
    # Auth is active whenever user accounts exist OR APP_PASSCODE is configured (always on Vercel)
    return bool(APP_PASSCODE) or IS_VERCEL or auth_registry.has_users()


def _set_session_cookie(response: Response, user: dict[str, Any]) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        create_session_token(user),
        httponly=True,
        samesite="lax",
        max_age=SESSION_MAX_AGE,
    )


@app.middleware("http")
async def auth_and_tenant_guard(request: Request, call_next):
    path = request.url.path
    public = (
        path in ("/", "/privacy", "/api/health", "/api/auth/status", "/api/auth/login", "/api/auth/register", "/api/auth/logout")
        or path.startswith("/static/")
    )
    if public:
        return await call_next(request)

    sess = _get_session(request)
    if sess is not None:
        request.state.session = sess
        request.state.store = tenant_manager.get_store(
            sess["tid"],
            check_remote=(request.method == "GET" and path != "/api/sync/status"),
        )
        return await call_next(request)

    if _auth_required():
        return JSONResponse(
            {"detail": "Sign in required. Please log in first."},
            status_code=401,
        )

    # Local dev mode with no passcode and no user accounts yet
    request.state.session = {"uid": "local", "tid": "default", "uname": "owner", "name": "Owner", "role": "OWNER"}
    request.state.store = tenant_manager.get_store("default")
    return await call_next(request)


# ---------- Pydantic Models ----------

class RegisterIn(BaseModel):
    username: str
    password: str
    display_name: str = ""
    business_name: str = ""
    invite_code: str = ""
    claim_passcode: str = ""


class LoginIn(BaseModel):
    username: str = ""
    password: str = ""
    passcode: str = ""  # Legacy APP_PASSCODE shortcut for existing owner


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
    stockist_name: str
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


class BillItemIn(BaseModel):
    lot_id: int
    qty: float
    bonus_pct: float = 0
    mrp: float | None = None
    ptr: float | None = None
    discount_pct: float = 0
    gst_pct: float = 0


class SaleBillIn(BaseModel):
    stockist_id: int | None = None
    stockist_name: str = ""
    party_id: int | None = None
    party_name: str = ""
    party_clinic: str = ""
    party_phone: str = ""
    bill_date: str = ""
    amount_paid: float = 0
    payment_method: str = "Cash"
    payment_reference: str = ""
    notes: str = ""
    items: list[BillItemIn]


class ModifyBillIn(BaseModel):
    party_name: str = ""
    party_clinic: str = ""
    party_phone: str = ""
    bill_date: str = ""
    notes: str | None = None
    reason: str
    items: list[BillItemIn]


class PaymentInstallmentIn(BaseModel):
    amount: float
    date: str = ""
    method: str = "Cash"
    reference: str = ""
    note: str = ""


class ReversePaymentIn(BaseModel):
    reason: str


class VoidBillIn(BaseModel):
    reason: str = "Voided by user"


class SettingsUpdateIn(BaseModel):
    business_name: str | None = None
    business_address: str | None = None
    business_phone: str | None = None
    payment_footer: str | None = None


# ---------- Staging Helpers (per-tenant isolated!) ----------

def _safe_filename(name: str) -> str:
    keep = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in (name or "upload.jpg"))
    return keep[:80] or "upload.jpg"


def _stage_file(st: InventoryStore, content: bytes, orig_name: str, content_type: str) -> dict[str, Any]:
    token = f"{uuid.uuid4().hex}_{_safe_filename(orig_name)}"
    dest = st.staging_dir / token
    dest.write_bytes(content)
    if st.write_through and st.drive is not None:
        st.drive.upload_bytes(token, st._rpath(DRIVE_STAGING_DIR), content, content_type or "image/jpeg", overwrite=False)
    return {
        "token": token,
        "original_filename": orig_name or "photo.jpg",
        "content_type": content_type or "image/jpeg",
        "size_bytes": len(content),
        "preview_url": f"/api/staging/{token}",
    }


def _promote_staged_images(
    st: InventoryStore, tokens: list[str], company_name: str, bill_no: str, bill_date: str
) -> list[dict[str, Any]]:
    month = bill_date[:7] if re.match(r"^\d{4}-\d{2}", bill_date or "") else date.today().strftime("%Y-%m")
    folder_label = f"{slugify_name(company_name, 20)}_{slugify_name(bill_no or 'NoBill', 16)}_{uuid.uuid4().hex[:4]}"
    rel_folder = f"{month}/{folder_label}"
    target_dir = st.uploads_dir / rel_folder
    promoted: list[dict[str, Any]] = []
    for idx, tok in enumerate(tokens, start=1):
        safe_tok = Path(tok).name
        src = st.staging_dir / safe_tok
        if not src.exists():
            fetched = st.fetch_remote_file_to_cache(src, DRIVE_STAGING_DIR, safe_tok)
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


# ---------- Multi-User Auth & Workspace Team ----------

@app.get("/api/auth/status")
def auth_status(request: Request) -> dict[str, Any]:
    sess = _get_session(request)
    return {
        "auth_required": _auth_required(),
        "allow_signup": ALLOW_SIGNUP,
        "legacy_passcode_available": bool(APP_PASSCODE),
        "has_users": auth_registry.has_users(),
        "authenticated": sess is not None or not _auth_required(),
        "user": (
            {
                "username": sess["uname"],
                "display_name": sess["name"],
                "tenant_id": sess["tid"],
                "role": sess["role"],
            }
            if sess
            else None
        ),
    }


@app.post("/api/auth/register")
def auth_register(payload: RegisterIn, response: Response) -> dict[str, Any]:
    if not ALLOW_SIGNUP and not payload.invite_code.strip() and not payload.claim_passcode.strip():
        raise HTTPException(status_code=403, detail="Open signup is disabled. Provide a workspace invite code.")
    try:
        user = auth_registry.register_user(
            username=payload.username,
            password=payload.password,
            display_name=payload.display_name,
            business_name=payload.business_name,
            invite_code=payload.invite_code,
            claim_default_with_passcode=payload.claim_passcode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # Initialize the tenant's business name on first workspace creation
    if user["role"] == "OWNER" and payload.business_name.strip():
        st = tenant_manager.get_store(user["tenant_id"], business_name=payload.business_name.strip())
        if st.get_settings().get("business_name") != payload.business_name.strip():
            st.update_settings({"business_name": payload.business_name.strip()})

    _set_session_cookie(response, user)
    return {
        "ok": True,
        "user": {
            "username": user["username"],
            "display_name": user["display_name"],
            "tenant_id": user["tenant_id"],
            "role": user["role"],
        },
    }


@app.post("/api/auth/login")
def auth_login(payload: LoginIn, response: Response) -> dict[str, Any]:
    # Support legacy APP_PASSCODE sign-in for existing owner
    if payload.passcode and not payload.username:
        user = auth_registry.legacy_passcode_session(payload.passcode)
        if not user:
            raise HTTPException(status_code=401, detail="Wrong passcode.")
        _set_session_cookie(response, user)
        return {"ok": True, "user": {"username": user["username"], "display_name": user["display_name"], "tenant_id": user["tenant_id"], "role": user["role"]}}

    user = auth_registry.authenticate(payload.username, payload.password)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid username/email or password.")
    _set_session_cookie(response, user)
    return {
        "ok": True,
        "user": {
            "username": user["username"],
            "display_name": user["display_name"],
            "tenant_id": user["tenant_id"],
            "role": user["role"],
        },
    }


@app.post("/api/auth/logout")
def auth_logout(response: Response) -> dict[str, Any]:
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


@app.get("/api/team")
def api_get_team(request: Request) -> dict[str, Any]:
    user = _current_user(request)
    tenant = auth_registry.get_tenant(user["tid"]) or {"tenant_id": user["tid"], "name": "Workspace", "invite_code": ""}
    members = auth_registry.get_team_members(user["tid"])
    return {
        "tenant_id": user["tid"],
        "workspace_name": tenant.get("name", ""),
        "invite_code": tenant.get("invite_code", "") if user.get("role") == "OWNER" else "",
        "role": user.get("role", "OWNER"),
        "members": members,
    }


@app.post("/api/team/invite/regenerate")
def api_regen_invite(request: Request) -> dict[str, str]:
    user = _current_user(request)
    if user.get("role") != "OWNER":
        raise HTTPException(status_code=403, detail="Only the workspace owner can regenerate the invite code.")
    return {"invite_code": auth_registry.regenerate_invite_code(user["tid"])}


# ---------- Health & Sync ----------

@app.get("/api/health")
def health(request: Request) -> dict[str, Any]:
    sess = _get_session(request)
    # Public health ping stays lightweight & never leaks private tenant stats when unauthenticated
    if sess is None and _auth_required():
        return {
            "status": "ok",
            "runtime": "vercel-serverless" if IS_VERCEL else "standard",
            "sync_write_through": SYNC_WRITE_THROUGH,
            "multi_tenant": True,
            "gdrive_connected": tenant_manager.drive is not None,
        }
    st = tenant_manager.get_store(sess["tid"] if sess else "default")
    ai_stats = st.get_ai_spend_summary()
    bills_summary = st.list_sale_bills()["summary"]
    return {
        "status": "ok",
        "runtime": "vercel-serverless" if IS_VERCEL else "standard",
        "sync_write_through": SYNC_WRITE_THROUGH,
        "multi_tenant": True,
        "storage": st.get_sync_status(),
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
            "active_products": st.get_active_product_count(),
            "sales_count": bills_summary["count"],
            "total_billed": bills_summary["total_billed"],
            "total_due": bills_summary["total_due"],
        },
    }


@app.get("/api/sync/status")
def api_sync_status(request: Request) -> dict[str, Any]:
    return _current_store(request).get_sync_status()


@app.post("/api/sync/now")
def api_sync_now(request: Request, compact: bool = Query(default=True)) -> dict[str, Any]:
    st = _current_store(request)
    if not st.drive:
        return {"ok": True, "message": "Google Drive not configured yet (local cache mode).", "sync": st.get_sync_status()}
    try:
        st.sync_now(force_compact=compact)
        return {"ok": True, "sync": st.get_sync_status()}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Drive sync failed: {exc}")


@app.get("/api/meta")
def meta(request: Request) -> dict[str, Any]:
    return _current_store(request).get_meta()


@app.put("/api/settings")
def api_update_settings(request: Request, payload: SettingsUpdateIn) -> dict[str, str]:
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    return _current_store(request).update_settings(updates)


# ---------- Per-Tenant Staging & Archived Photos ----------

@app.get("/api/staging/{token}")
def serve_staged_image(request: Request, token: str) -> FileResponse:
    st = _current_store(request)
    safe_tok = Path(token).name
    path = st.staging_dir / safe_tok
    if not path.exists():
        fetched = st.fetch_remote_file_to_cache(path, DRIVE_STAGING_DIR, safe_tok)
        if not fetched:
            raise HTTPException(status_code=404, detail="Staged image not found")
    return FileResponse(str(path))


@app.get("/api/uploads/{rel_path:path}")
def serve_uploaded_image(request: Request, rel_path: str) -> FileResponse:
    st = _current_store(request)
    clean_rel = rel_path.replace("\\", "/")
    resolved = (st.uploads_dir / clean_rel).resolve()
    if st.uploads_dir.resolve() not in resolved.parents:
        raise HTTPException(status_code=400, detail="Invalid path")
    if not resolved.exists():
        remote_folder = f"{DRIVE_PHOTOS_DIR}/{clean_rel.rsplit('/', 1)[0]}" if "/" in clean_rel else DRIVE_PHOTOS_DIR
        remote_name = clean_rel.rsplit("/", 1)[-1]
        fetched = st.fetch_remote_file_to_cache(resolved, remote_folder, remote_name)
        if not fetched:
            raise HTTPException(status_code=404, detail="Image not found in cache or Google Drive")
    return FileResponse(str(resolved))


# ---------- Flow A: Company -> Stockist Intake ----------

@app.post("/api/intake/extract")
async def intake_extract(request: Request, files: list[UploadFile] = File(...)) -> dict[str, Any]:
    st = _current_store(request)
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

    if st.write_through and st.drive is not None:
        st.drive.ensure_folder_path(st._rpath(DRIVE_STAGING_DIR))
    with ThreadPoolExecutor(max_workers=4) as pool:
        ocr_fut = pool.submit(extract_bill_from_images, raw_bytes_list, st)
        stage_futs = [pool.submit(_stage_file, st, d, n, ct) for d, n, ct in raw_items]
        try:
            extracted = ocr_fut.result()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        staged = [fut.result() for fut in stage_futs]

    duplicates = st.check_duplicate_source_doc(
        extracted.get("company_name", ""), extracted.get("bill_no", ""), extracted.get("bill_date", "")
    )
    return {"extracted": extracted, "staged_images": staged, "duplicates": duplicates}


@app.post("/api/intake/commit")
def intake_commit(request: Request, payload: IntakeCommitIn) -> dict[str, Any]:
    st = _current_store(request)
    promoted = _promote_staged_images(st, payload.staging_tokens, payload.company_name, payload.bill_no, payload.bill_date)
    try:
        res = st.commit_intake(payload.model_dump(), images_meta=promoted)
        res["sync"] = st.get_sync_status()
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/intake/documents")
def list_source_documents(request: Request) -> list[dict[str, Any]]:
    return _current_store(request).list_source_documents()


@app.get("/api/intake/documents/{doc_id}")
def get_source_document(request: Request, doc_id: int) -> dict[str, Any]:
    doc = _current_store(request).get_source_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Source document not found")
    return doc


# ---------- Inventory (Product -> Lots) & Traceability ----------

@app.get("/api/inventory")
def api_inventory(
    request: Request,
    stockist_id: int | None = Query(default=None),
    search: str = Query(default=""),
    include_zero: bool = Query(default=False),
) -> list[dict[str, Any]]:
    return _current_store(request).list_grouped_inventory(stockist_id=stockist_id, search=search, include_zero=include_zero)


@app.get("/api/lots/{lot_id}/trace")
def api_lot_trace(request: Request, lot_id: int) -> dict[str, Any]:
    trace = _current_store(request).get_lot_trace(lot_id)
    if not trace:
        raise HTTPException(status_code=404, detail="Lot not found")
    return trace


@app.post("/api/lots/{lot_id}/adjust")
def api_adjust_lot(request: Request, lot_id: int, payload: AdjustStockIn) -> dict[str, Any]:
    st = _current_store(request)
    try:
        res = st.adjust_lot_stock(lot_id, payload.qty_delta, payload.reason)
        res["sync"] = st.get_sync_status()
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/snapshot")
def api_snapshot(
    request: Request,
    fmt: str = Query(default="html", pattern="^(html|pdf|csv)$"),
    stockist_id: int | None = Query(default=None),
) -> Response:
    st = _current_store(request)
    groups = st.list_grouped_inventory(stockist_id=stockist_id, include_zero=False)
    settings = st.get_settings()
    label = "All Stockists"
    if stockist_id:
        for s in st.get_meta()["stockists"]:
            if int(s["stockist_id"]) == int(stockist_id):
                label = s["name"]
                break
    stamp = date.today().strftime("%Y%m%d")
    if fmt == "html":
        return HTMLResponse(
            content=generate_inventory_snapshot_html(groups, settings, label),
            headers={"Content-Disposition": f'attachment; filename="inventory_snapshot_{stamp}.html"'},
        )
    if fmt == "pdf":
        return Response(
            content=generate_inventory_snapshot_pdf(groups, settings, label),
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="inventory_snapshot_{stamp}.pdf"'},
        )
    return Response(
        content=generate_inventory_csv(groups),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="inventory_snapshot_{stamp}.csv"'},
    )


# ---------- Flow B: Stockist -> Party (Estimated Bills, Edits & Installment Ledger) ----------

@app.post("/api/sales")
def api_create_sale(request: Request, payload: SaleBillIn) -> dict[str, Any]:
    st = _current_store(request)
    actor = _current_user(request)["name"]
    try:
        bill = st.create_sale_bill(payload.model_dump(), actor=actor)
        settings = st.get_settings()
        pdf_path = generate_estimated_bill_pdf(bill, settings, out_path=st.bills_dir / bill["pdf_rel_path"])
        st.queue_bill_pdf_and_flush(bill, pdf_path, overwrite=False)
        bill["sync"] = st.get_sync_status()
        return bill
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.put("/api/sales/{bill_id}")
def api_modify_sale(request: Request, bill_id: int, payload: ModifyBillIn) -> dict[str, Any]:
    st = _current_store(request)
    actor = _current_user(request)["name"]
    try:
        bill = st.modify_sale_bill(bill_id, payload.model_dump(), actor=actor)
        settings = st.get_settings()
        pdf_path = generate_estimated_bill_pdf(bill, settings, out_path=st.bills_dir / bill["pdf_rel_path"])
        st.queue_bill_pdf_and_flush(bill, pdf_path, overwrite=True)
        bill["sync"] = st.get_sync_status()
        return bill
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/sales")
def api_list_sales(
    request: Request,
    stockist_id: int | None = Query(default=None),
    party_id: int | None = Query(default=None),
    status: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    search: str = Query(default=""),
) -> dict[str, Any]:
    return _current_store(request).list_sale_bills(stockist_id, party_id, status, date_from, date_to, search)


@app.get("/api/sales/export/csv")
def api_export_sales_csv(
    request: Request,
    stockist_id: int | None = Query(default=None),
    party_id: int | None = Query(default=None),
    status: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    search: str = Query(default=""),
) -> Response:
    res = _current_store(request).list_sale_bills(stockist_id, party_id, status, date_from, date_to, search)
    stamp = date.today().strftime("%Y%m%d")
    return Response(
        content=generate_sale_register_csv(res["bills"]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="sale_register_{stamp}.csv"'},
    )


@app.get("/api/sales/{bill_id}")
def api_get_sale(request: Request, bill_id: int) -> dict[str, Any]:
    bill = _current_store(request).get_sale_bill(bill_id)
    if not bill:
        raise HTTPException(status_code=404, detail="Estimated Bill not found")
    return bill


@app.get("/api/sales/{bill_id}/pdf")
def api_sale_pdf(request: Request, bill_id: int) -> FileResponse:
    st = _current_store(request)
    bill = st.get_sale_bill(bill_id)
    if not bill:
        raise HTTPException(status_code=404, detail="Estimated Bill not found")
    rel = (bill.get("pdf_rel_path") or f"{bill['bill_number']}.pdf").replace("\\", "/")
    pdf_path = st.bills_dir / rel
    # Always re-render fresh if missing so Payment Ledger & latest Rev# appear accurately!
    settings = st.get_settings()
    pdf_path = generate_estimated_bill_pdf(bill, settings, out_path=pdf_path)
    return FileResponse(
        str(pdf_path),
        media_type="application/pdf",
        filename=f"{bill['bill_number']}_ESTIMATED_BILL.pdf",
    )


@app.post("/api/sales/{bill_id}/payments")
def api_record_payment(request: Request, bill_id: int, payload: PaymentInstallmentIn) -> dict[str, Any]:
    st = _current_store(request)
    actor = _current_user(request)["name"]
    try:
        bill = st.record_bill_payment(
            bill_id=bill_id,
            amount=payload.amount,
            pay_date=payload.date,
            method=payload.method,
            reference=payload.reference,
            note=payload.note,
            actor=actor,
        )
        bill["sync"] = st.get_sync_status()
        return bill
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/sales/{bill_id}/payments/{payment_id}/reverse")
def api_reverse_payment(request: Request, bill_id: int, payment_id: int, payload: ReversePaymentIn) -> dict[str, Any]:
    st = _current_store(request)
    actor = _current_user(request)["name"]
    try:
        bill = st.reverse_bill_payment(bill_id, payment_id, payload.reason, actor=actor)
        bill["sync"] = st.get_sync_status()
        return bill
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/sales/{bill_id}/void")
def api_void_bill(request: Request, bill_id: int, payload: VoidBillIn) -> dict[str, Any]:
    st = _current_store(request)
    actor = _current_user(request)["name"]
    try:
        bill = st.void_sale_bill(bill_id, payload.reason, actor=actor)
        settings = st.get_settings()
        pdf_path = generate_estimated_bill_pdf(bill, settings, out_path=st.bills_dir / bill["pdf_rel_path"])
        st.queue_bill_pdf_and_flush(bill, pdf_path, overwrite=True)
        bill["sync"] = st.get_sync_status()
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
        <p>This is a multi-workspace inventory and billing web application (Company &rarr; Stockist &rarr; Party).</p>
        <p>Each workspace's data is isolated separately. Google Drive access uses the restricted <code>drive.file</code> scope solely to store and retrieve inventory records, bill photos, and Estimated Bill PDFs created by this app inside the configured Google Drive folder. No data is sold or shared with third parties.</p>
        <p>Invoice photos submitted for OCR extraction are sent to the configured AI provider (Google Gemini API) solely to extract structured line items for review.</p>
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


app.add_middleware(_VercelPathRestoreMiddleware)
