"""FastAPI backend for Inventory Manager."""
from __future__ import annotations

import hashlib
import mimetypes
import re
import secrets
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode

import requests as _requests
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .ai_extractor import extract_bill_from_inputs
from .auth import (
    SESSION_COOKIE,
    SESSION_MAX_AGE,
    create_session_token,
    get_session_refresh_token,
    verify_session_token,
)
from .config import (
    BASE_DIR,
    ENABLE_OPENAI_FALLBACK,
    GDRIVE_ROOT_FOLDER_NAME,
    GDRIVE_WEB_CLIENT_ID,
    GDRIVE_WEB_CLIENT_SECRET,
    GEMINI_API_KEY,
    GEMINI_MODELS,
    GOOGLE_REDIRECT_URI,
    IS_VERCEL,
    OPENAI_LIFETIME_BUDGET_USD,
    OPENAI_MODEL,
    SYNC_WRITE_THROUGH,
)
from .sharing import SharingRegistry, normalize_email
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
sharing_registry = SharingRegistry(master_drive=tenant_manager.drive)
OAUTH_STATE_COOKIE = "inv_oauth_state"


def _parse_min_seq(request: Request) -> int:
    raw = request.headers.get("x-min-seq", "").strip()
    try:
        return max(int(raw), 0)
    except ValueError:
        return 0


def _resolve_store_for_session(
    sess: dict[str, Any], check_remote: bool = False, min_seq: int = 0
) -> InventoryStore:
    if sess.get("drive_mode") == "user_drive":
        rt = get_session_refresh_token(sess)
        if not rt or not GDRIVE_WEB_CLIENT_ID or not GDRIVE_WEB_CLIENT_SECRET:
            raise HTTPException(status_code=401, detail="Google Drive session expired. Please sign in with Google again.")
        return tenant_manager.get_user_drive_store(
            owner_id=sess["uid"],
            refresh_token=rt,
            client_id=GDRIVE_WEB_CLIENT_ID,
            client_secret=GDRIVE_WEB_CLIENT_SECRET,
            root_folder_name=GDRIVE_ROOT_FOLDER_NAME,
            check_remote=check_remote,
            business_name=sess.get("name", ""),
            min_seq=min_seq,
        )
    return tenant_manager.get_store(sess["tid"], check_remote=check_remote, min_seq=min_seq)


def _google_redirect_uri(request: Request) -> str:
    if GOOGLE_REDIRECT_URI:
        return GOOGLE_REDIRECT_URI
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}/api/auth/google/callback"


def _user_owner_id(sess: dict[str, Any]) -> str:
    return sess["uid"] if sess.get("drive_mode") == "user_drive" else sess.get("tid", "default")


def _user_email(sess: dict[str, Any]) -> str:
    return normalize_email(sess.get("email") or (sess.get("uname") if "@" in (sess.get("uname") or "") else ""))


def _owner_store_for_viewer(owner_id: str, viewer_email: str) -> tuple[InventoryStore, dict[str, Any]]:
    access = sharing_registry.authorize_and_get_owner_access(owner_id, viewer_email)
    if not access:
        raise HTTPException(status_code=403, detail="You are not authorized to view this workspace.")
    if access["drive_mode"] == "user_drive":
        if not access["refresh_token"] or not GDRIVE_WEB_CLIENT_ID or not GDRIVE_WEB_CLIENT_SECRET:
            raise HTTPException(status_code=503, detail="Owner's shared Google Drive connection needs to be refreshed.")
        st = tenant_manager.get_user_drive_store(
            owner_id=owner_id,
            refresh_token=access["refresh_token"],
            client_id=GDRIVE_WEB_CLIENT_ID,
            client_secret=GDRIVE_WEB_CLIENT_SECRET,
            root_folder_name=access["root_folder_name"],
            check_remote=True,
        )
    else:
        st = tenant_manager.get_store(owner_id, check_remote=True)
    return st, access


@asynccontextmanager
async def lifespan(_app: FastAPI):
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
    # Always require one-click Google Sign-In when Google Web OAuth is configured (or on Vercel)
    return bool(GDRIVE_WEB_CLIENT_ID and GDRIVE_WEB_CLIENT_SECRET) or IS_VERCEL


def _set_session_cookie(response: Response, user: dict[str, Any], google_refresh_token: str = "") -> None:
    response.set_cookie(
        SESSION_COOKIE,
        create_session_token(user, google_refresh_token=google_refresh_token),
        httponly=True,
        samesite="lax",
        max_age=SESSION_MAX_AGE,
    )


@app.middleware("http")
async def auth_and_tenant_guard(request: Request, call_next):
    path = request.url.path
    public = (
        path in (
            "/", "/shared", "/privacy", "/sw.js", "/favicon.ico",
            "/api/health",
            "/api/auth/status", "/api/auth/logout",
            "/api/auth/google/start", "/api/auth/google/callback",
        )
        or path.startswith("/static/")
    )
    if public:
        resp = await call_next(request)
        if path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    sess = _get_session(request)
    min_seq = _parse_min_seq(request)
    if sess is not None:
        request.state.session = sess
        # `/api/sharing/*` & `/api/shared/*` resolve stores explicitly (never force opening user's own Drive needlessly)
        if not path.startswith("/api/sharing/") and not path.startswith("/api/shared/"):
            try:
                request.state.store = _resolve_store_for_session(
                    sess,
                    check_remote=(request.method == "GET" and path != "/api/sync/status"),
                    min_seq=min_seq,
                )
            except HTTPException as exc:
                return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        resp = await call_next(request)
        if path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
            st = getattr(request.state, "store", None)
            if st is not None:
                resp.headers["X-Store-Seq"] = str(st.get_last_event_seq())
        return resp

    if _auth_required():
        return JSONResponse({"detail": "Sign in required. Please log in first."}, status_code=401)

    request.state.session = {"uid": "local", "tid": "default", "uname": "owner", "email": "", "name": "Owner", "role": "OWNER", "drive_mode": "master_drive"}
    request.state.store = tenant_manager.get_store("default", min_seq=min_seq)
    resp = await call_next(request)
    if path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Store-Seq"] = str(request.state.store.get_last_event_seq())
    return resp


# ---------- Pydantic Models ----------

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


class WriteOffLotIn(BaseModel):
    qty: float | None = None
    reason_code: str
    reason: str


class UpdateLotIn(BaseModel):
    product_name: str | None = None
    stockist_name: str | None = None
    company_name: str | None = None
    batch_no: str | None = None
    expiry_date: str | None = None
    available_qty: float | None = None
    purchase_rate: float | None = None
    mrp: float | None = None
    sale_rate: float | None = None
    discount_pct: float | None = None
    gst_pct: float | None = None
    hsn_code: str | None = None
    pack_size: str | None = None
    rack_location: str | None = None
    mfg_date: str | None = None
    reason: str = ""


class ReturnItemIn(BaseModel):
    sale_item_id: int
    qty: float
    condition: str = "SALEABLE"


class SaleReturnIn(BaseModel):
    items: list[ReturnItemIn]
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
    tax_mode: str = "INTRA"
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
    business_gstin: str | None = None
    business_dl_no: str | None = None
    payment_footer: str | None = None


class SharingSettingsIn(BaseModel):
    visible: bool
    allowed_emails: list[str] = Field(default_factory=list)
    business_name: str = ""


class CatalogCompanyIn(BaseModel):
    name: str
    phone: str = ""
    address: str = ""
    gstin: str = ""
    dl_no: str = ""


class CatalogProductIn(BaseModel):
    name: str
    company_id: int | None = None
    hsn_code: str = ""
    pack_size: str = ""


class CatalogStockistIn(BaseModel):
    name: str
    phone: str = ""
    address: str = ""
    gstin: str = ""
    dl_no: str = ""


class CatalogPartyIn(BaseModel):
    name: str
    clinic_name: str = ""
    phone: str = ""
    gstin: str = ""
    dl_no: str = ""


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
        prefix = "doc" if ext == ".pdf" else ("note" if ext in (".txt", ".csv", ".tsv") else "photo")
        clean_name = f"{prefix}_{idx}{ext}"
        dest = target_dir / clean_name
        src.replace(dest)
        ctype = mimetypes.guess_type(dest.name)[0] or ("application/pdf" if ext == ".pdf" else "application/octet-stream")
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


# ---------- Auth ----------

@app.get("/api/auth/status")
def auth_status(request: Request) -> dict[str, Any]:
    sess = _get_session(request)
    return {
        "auth_required": _auth_required(),
        "google_oauth_enabled": bool(GDRIVE_WEB_CLIENT_ID and GDRIVE_WEB_CLIENT_SECRET),
        "authenticated": sess is not None or not _auth_required(),
        "user": (
            {
                "username": sess["uname"],
                "email": _user_email(sess),
                "display_name": sess["name"],
                "tenant_id": sess["tid"],
                "owner_id": _user_owner_id(sess),
                "role": sess["role"],
                "drive_mode": sess.get("drive_mode", "user_drive"),
            }
            if sess
            else None
        ),
    }


@app.get("/api/auth/google/start")
def auth_google_start(request: Request, next: str = Query(default="/")) -> RedirectResponse:
    if not GDRIVE_WEB_CLIENT_ID or not GDRIVE_WEB_CLIENT_SECRET:
        raise HTTPException(
            status_code=501,
            detail="Google Web OAuth is not configured yet (set GDRIVE_WEB_CLIENT_ID and GOOGLE_WEB_CLIENT_SECRET).",
        )
    safe_next = next if next.startswith("/") and not next.startswith("//") else "/"
    state = f"{secrets.token_urlsafe(18)}|{safe_next}"
    params = {
        "client_id": GDRIVE_WEB_CLIENT_ID,
        "redirect_uri": _google_redirect_uri(request),
        "response_type": "code",
        "scope": "openid email profile https://www.googleapis.com/auth/drive.file",
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    resp = RedirectResponse(url=f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}", status_code=302)
    resp.set_cookie(OAUTH_STATE_COOKIE, state, httponly=True, samesite="lax", max_age=600)
    return resp


@app.get("/api/auth/google/callback")
def auth_google_callback(request: Request, code: str = "", state: str = "", error: str = "") -> RedirectResponse:
    if error:
        return RedirectResponse(url=f"/?auth_error={error}", status_code=302)
    expected_state = request.cookies.get(OAUTH_STATE_COOKIE, "")
    if not code or not state or not expected_state or state != expected_state:
        return RedirectResponse(url="/?auth_error=invalid_oauth_state", status_code=302)
    next_path = state.split("|", 1)[1] if "|" in state else "/"
    if not next_path.startswith("/") or next_path.startswith("//"):
        next_path = "/"

    tok_resp = _requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "code": code,
            "client_id": GDRIVE_WEB_CLIENT_ID,
            "client_secret": GDRIVE_WEB_CLIENT_SECRET,
            "redirect_uri": _google_redirect_uri(request),
            "grant_type": "authorization_code",
        },
        timeout=20,
    )
    if tok_resp.status_code != 200:
        return RedirectResponse(url="/?auth_error=token_exchange_failed", status_code=302)
    tok = tok_resp.json()
    access_token = tok.get("access_token", "")
    refresh_token = tok.get("refresh_token", "")
    if not access_token or not refresh_token:
        return RedirectResponse(url="/?auth_error=missing_refresh_token", status_code=302)

    uinfo = _requests.get(
        "https://www.googleapis.com/oauth2/v3/userinfo",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=15,
    )
    if uinfo.status_code != 200:
        return RedirectResponse(url="/?auth_error=userinfo_failed", status_code=302)
    profile = uinfo.json()
    email = normalize_email(profile.get("email", ""))
    if not email:
        return RedirectResponse(url="/?auth_error=no_email", status_code=302)

    owner_id = "g_" + hashlib.sha256(email.encode("utf-8")).hexdigest()[:12]
    user = {
        "user_id": owner_id,
        "tenant_id": owner_id,
        "username": email,
        "email": email,
        "display_name": (profile.get("name") or email.split("@")[0]).strip(),
        "role": "OWNER",
        "drive_mode": "user_drive",
    }
    # Warm-init the user's OWN Google Drive folder (`inventory-manager/`) right away
    try:
        tenant_manager.get_user_drive_store(
            owner_id=owner_id,
            refresh_token=refresh_token,
            client_id=GDRIVE_WEB_CLIENT_ID,
            client_secret=GDRIVE_WEB_CLIENT_SECRET,
            root_folder_name=GDRIVE_ROOT_FOLDER_NAME,
            business_name=user["display_name"],
        )
    except Exception:
        pass

    # If the user previously opted into sharing, keep their encrypted token fresh automatically
    cur_share = sharing_registry.get_my_settings(owner_id, email, user["display_name"])
    if cur_share.get("visible"):
        try:
            sharing_registry.update_my_settings(
                owner_id=owner_id,
                owner_email=email,
                display_name=user["display_name"],
                business_name=cur_share.get("business_name") or user["display_name"],
                visible=True,
                allowed_emails=cur_share.get("allowed_emails") or [],
                refresh_token=refresh_token,
                root_folder_name=GDRIVE_ROOT_FOLDER_NAME,
                drive_mode="user_drive",
            )
        except Exception:
            pass

    resp = RedirectResponse(url=next_path, status_code=302)
    resp.delete_cookie(OAUTH_STATE_COOKIE)
    _set_session_cookie(resp, user, google_refresh_token=refresh_token)
    return resp


@app.post("/api/auth/logout")
def auth_logout(response: Response) -> dict[str, Any]:
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


# ---------- Health & Sync ----------

@app.get("/api/health")
def health(request: Request, response: Response) -> dict[str, Any]:
    sess = _get_session(request)
    if sess is None and _auth_required():
        return {
            "status": "ok",
            "runtime": "vercel-serverless" if IS_VERCEL else "standard",
            "sync_write_through": SYNC_WRITE_THROUGH,
            "gdrive_connected": tenant_manager.drive is not None,
        }
    min_seq = _parse_min_seq(request)
    try:
        st = (
            _resolve_store_for_session(sess, check_remote=True, min_seq=min_seq)
            if sess
            else tenant_manager.get_store("default", min_seq=min_seq)
        )
    except HTTPException:
        return {"status": "ok", "runtime": "vercel-serverless" if IS_VERCEL else "standard", "needs_reauth": True}
    response.headers["X-Store-Seq"] = str(st.get_last_event_seq())
    ai_stats = st.get_ai_spend_summary()
    bills_summary = st.list_sale_bills()["summary"]
    return {
        "status": "ok",
        "runtime": "vercel-serverless" if IS_VERCEL else "standard",
        "sync_write_through": SYNC_WRITE_THROUGH,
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


@app.get("/api/analytics")
def api_analytics(
    request: Request,
    stockist_id: int | None = Query(default=None),
    low_stock: float = Query(default=10.0, ge=0),
    expiring_days: int = Query(default=90, ge=1, le=3650),
    months: int = Query(default=12, ge=0, le=120),
) -> dict[str, Any]:
    return _current_store(request).get_analytics(
        stockist_id=stockist_id,
        low_stock_threshold=low_stock,
        expiring_days=expiring_days,
        months=months,
    )


@app.put("/api/settings")
def api_update_settings(request: Request, payload: SettingsUpdateIn) -> dict[str, str]:
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    return _current_store(request).update_settings(updates)


@app.get("/api/backup/export")
def api_backup_export(request: Request) -> Response:
    import json as _json
    data = _current_store(request).export_backup_data()
    stamp = date.today().strftime("%Y%m%d")
    return Response(
        content=_json.dumps(data, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="inventory_backup_{stamp}.json"'},
    )


# ---------- Master Catalog CRUD ----------

@app.post("/api/catalog/companies")
def api_create_company(request: Request, payload: CatalogCompanyIn) -> dict[str, Any]:
    try:
        return _current_store(request).save_company(payload.name, payload.phone, payload.address, payload.gstin, payload.dl_no)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.put("/api/catalog/companies/{company_id}")
def api_update_company(request: Request, company_id: int, payload: CatalogCompanyIn) -> dict[str, Any]:
    try:
        return _current_store(request).save_company(payload.name, payload.phone, payload.address, payload.gstin, payload.dl_no, company_id=company_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/catalog/companies/{company_id}")
def api_delete_company(request: Request, company_id: int) -> dict[str, Any]:
    try:
        _current_store(request).delete_company(company_id)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/catalog/products")
def api_create_product(request: Request, payload: CatalogProductIn) -> dict[str, Any]:
    try:
        return _current_store(request).save_product(payload.name, payload.company_id, payload.hsn_code, payload.pack_size)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.put("/api/catalog/products/{product_id}")
def api_update_product(request: Request, product_id: int, payload: CatalogProductIn) -> dict[str, Any]:
    try:
        return _current_store(request).save_product(payload.name, payload.company_id, payload.hsn_code, payload.pack_size, product_id=product_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/catalog/products/{product_id}")
def api_delete_product(request: Request, product_id: int) -> dict[str, Any]:
    try:
        _current_store(request).delete_product(product_id)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/catalog/stockists")
def api_create_stockist(request: Request, payload: CatalogStockistIn) -> dict[str, Any]:
    try:
        return _current_store(request).save_stockist(payload.name, payload.phone, payload.address, payload.gstin, payload.dl_no)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.put("/api/catalog/stockists/{stockist_id}")
def api_update_stockist(request: Request, stockist_id: int, payload: CatalogStockistIn) -> dict[str, Any]:
    try:
        return _current_store(request).save_stockist(payload.name, payload.phone, payload.address, payload.gstin, payload.dl_no, stockist_id=stockist_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/catalog/stockists/{stockist_id}")
def api_delete_stockist(request: Request, stockist_id: int) -> dict[str, Any]:
    try:
        _current_store(request).delete_stockist(stockist_id)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/catalog/parties")
def api_create_party(request: Request, payload: CatalogPartyIn) -> dict[str, Any]:
    try:
        return _current_store(request).save_party(payload.name, payload.clinic_name, payload.phone, payload.gstin, payload.dl_no)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.put("/api/catalog/parties/{party_id}")
def api_update_party(request: Request, party_id: int, payload: CatalogPartyIn) -> dict[str, Any]:
    try:
        return _current_store(request).save_party(payload.name, payload.clinic_name, payload.phone, payload.gstin, payload.dl_no, party_id=party_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/catalog/parties/{party_id}")
def api_delete_party(request: Request, party_id: int) -> dict[str, Any]:
    try:
        _current_store(request).delete_party(party_id)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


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
async def intake_extract(
    request: Request,
    files: list[UploadFile] = File(default=[]),
    text: str = Form(default=""),
) -> dict[str, Any]:
    st = _current_store(request)
    raw_items: list[tuple[bytes, str, str]] = []
    raw_images: list[bytes] = []
    raw_pdfs: list[bytes] = []
    text_notes: list[str] = []

    if text and text.strip():
        note_bytes = text.strip().encode("utf-8")
        text_notes.append(text.strip())
        raw_items.append((note_bytes, "pasted_note.txt", "text/plain"))

    for f in files or []:
        data = await f.read()
        if not data:
            continue
        fname = f.filename or "upload"
        ext = Path(fname).suffix.lower()
        ctype = (f.content_type or mimetypes.guess_type(fname)[0] or "").lower()
        if ctype == "application/pdf" or ext == ".pdf":
            if not data[:5].startswith(b"%PDF-"):
                raise HTTPException(status_code=400, detail=f"Invalid PDF file: {fname}")
            raw_pdfs.append(data)
            raw_items.append((data, fname, "application/pdf"))
        elif ctype.startswith("text/") or ext in (".txt", ".csv", ".tsv", ".log"):
            try:
                decoded = data.decode("utf-8")
            except UnicodeDecodeError:
                decoded = data.decode("latin-1", errors="replace")
            if decoded.strip():
                text_notes.append(f"[File: {fname}]\n{decoded.strip()}")
            raw_items.append((data, fname, ctype or "text/plain"))
        elif ctype.startswith("image/") or ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic", ".heif"):
            raw_images.append(data)
            raw_items.append((data, fname, ctype or "image/jpeg"))
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported file type: {fname}. Use images, PDF, TXT, or CSV.")

    if not raw_images and not raw_pdfs and not text_notes:
        raise HTTPException(status_code=400, detail="Add at least one photo, PDF, text file, or note.")

    if st.write_through and st.drive is not None:
        st.drive.ensure_folder_path(st._rpath(DRIVE_STAGING_DIR))
    with ThreadPoolExecutor(max_workers=4) as pool:
        ocr_fut = pool.submit(extract_bill_from_inputs, raw_images, raw_pdfs, text_notes, st)
        stage_futs = [pool.submit(_stage_file, st, d, n, ct) for d, n, ct in raw_items]
        try:
            extracted = ocr_fut.result()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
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
    exclude_expired: bool = Query(default=False),
) -> list[dict[str, Any]]:
    return _current_store(request).list_grouped_inventory(
        stockist_id=stockist_id,
        search=search,
        include_zero=include_zero,
        exclude_expired=exclude_expired,
    )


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


@app.put("/api/lots/{lot_id}")
def api_update_lot(request: Request, lot_id: int, payload: UpdateLotIn) -> dict[str, Any]:
    st = _current_store(request)
    actor = _current_user(request)["name"]
    try:
        res = st.modify_lot(lot_id, payload.model_dump(exclude_unset=True), actor=actor)
        res["sync"] = st.get_sync_status()
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/lots/{lot_id}/write-off")
def api_write_off_lot(request: Request, lot_id: int, payload: WriteOffLotIn) -> dict[str, Any]:
    st = _current_store(request)
    actor = _current_user(request)["name"]
    try:
        res = st.write_off_lot(lot_id, payload.qty, payload.reason_code, payload.reason, actor=actor)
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


@app.post("/api/sales/{bill_id}/returns")
def api_sale_return(request: Request, bill_id: int, payload: SaleReturnIn) -> dict[str, Any]:
    st = _current_store(request)
    actor = _current_user(request)["name"]
    try:
        bill = st.create_sale_return(
            bill_id=bill_id,
            items=[it.model_dump() for it in payload.items],
            reason=payload.reason,
            actor=actor,
        )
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


# ---------- Separate Opt-In View-Only Sharing & Authorized Viewer API ----------

@app.get("/api/sharing/mine")
def api_sharing_mine(request: Request) -> dict[str, Any]:
    sess = _current_user(request)
    email = _user_email(sess)
    return {
        **sharing_registry.get_my_settings(_user_owner_id(sess), email, sess.get("name", "")),
        **sharing_registry.get_health(),
        "viewer_email": email,
        "drive_mode": sess.get("drive_mode", "master_drive"),
        "can_share": sess.get("role") == "OWNER",
    }


@app.put("/api/sharing/mine")
def api_sharing_update(request: Request, payload: SharingSettingsIn) -> dict[str, Any]:
    sess = _current_user(request)
    if sess.get("role") != "OWNER":
        raise HTTPException(status_code=403, detail="Only workspace owners can manage view-only access.")
    drive_mode = sess.get("drive_mode", "master_drive")
    rt = get_session_refresh_token(sess) if drive_mode == "user_drive" else ""
    try:
        return sharing_registry.update_my_settings(
            owner_id=_user_owner_id(sess),
            owner_email=_user_email(sess) or sess.get("uname", ""),
            display_name=sess.get("name", ""),
            business_name=payload.business_name,
            visible=payload.visible,
            allowed_emails=payload.allowed_emails,
            refresh_token=rt,
            root_folder_name=GDRIVE_ROOT_FOLDER_NAME,
            drive_mode=drive_mode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.get("/api/sharing/available")
def api_sharing_available(request: Request) -> dict[str, Any]:
    sess = _current_user(request)
    email = _user_email(sess)
    return {
        "viewer_email": email,
        "workspaces": sharing_registry.list_shared_with_me(email),
    }


# Read-only endpoints (GET only)

@app.get("/api/shared/{owner_id}/meta")
def api_shared_meta(request: Request, owner_id: str) -> dict[str, Any]:
    st, access = _owner_store_for_viewer(owner_id, _user_email(request.state.session))
    meta = st.get_meta()
    meta["shared_owner"] = {"business_name": access["business_name"], "display_name": access["display_name"], "owner_email": access["owner_email"]}
    meta["read_only"] = True
    return meta


@app.get("/api/shared/{owner_id}/inventory")
def api_shared_inventory(
    request: Request,
    owner_id: str,
    stockist_id: int | None = Query(default=None),
    search: str = Query(default=""),
    include_zero: bool = Query(default=False),
) -> list[dict[str, Any]]:
    st, _ = _owner_store_for_viewer(owner_id, _user_email(request.state.session))
    return st.list_grouped_inventory(stockist_id=stockist_id, search=search, include_zero=include_zero)


@app.get("/api/shared/{owner_id}/lots/{lot_id}/trace")
def api_shared_lot_trace(request: Request, owner_id: str, lot_id: int) -> dict[str, Any]:
    st, _ = _owner_store_for_viewer(owner_id, _user_email(request.state.session))
    trace = st.get_lot_trace(lot_id)
    if not trace:
        raise HTTPException(status_code=404, detail="Lot not found")
    return trace


@app.get("/api/shared/{owner_id}/sales")
def api_shared_sales(
    request: Request,
    owner_id: str,
    stockist_id: int | None = Query(default=None),
    party_id: int | None = Query(default=None),
    status: str = Query(default=""),
    search: str = Query(default=""),
) -> dict[str, Any]:
    st, _ = _owner_store_for_viewer(owner_id, _user_email(request.state.session))
    return st.list_sale_bills(stockist_id, party_id, status, search=search)


@app.get("/api/shared/{owner_id}/sales/{bill_id}")
def api_shared_sale_detail(request: Request, owner_id: str, bill_id: int) -> dict[str, Any]:
    st, _ = _owner_store_for_viewer(owner_id, _user_email(request.state.session))
    bill = st.get_sale_bill(bill_id)
    if not bill:
        raise HTTPException(status_code=404, detail="Bill not found")
    return bill


@app.get("/api/shared/{owner_id}/sales/{bill_id}/pdf")
def api_shared_sale_pdf(request: Request, owner_id: str, bill_id: int) -> FileResponse:
    st, _ = _owner_store_for_viewer(owner_id, _user_email(request.state.session))
    bill = st.get_sale_bill(bill_id)
    if not bill:
        raise HTTPException(status_code=404, detail="Bill not found")
    rel = (bill.get("pdf_rel_path") or f"{bill['bill_number']}.pdf").replace("\\", "/")
    pdf_path = generate_estimated_bill_pdf(bill, st.get_settings(), out_path=st.bills_dir / rel)
    return FileResponse(str(pdf_path), media_type="application/pdf", filename=f"{bill['bill_number']}_ESTIMATED_BILL.pdf")


@app.get("/api/shared/{owner_id}/uploads/{rel_path:path}")
def api_shared_upload(request: Request, owner_id: str, rel_path: str) -> FileResponse:
    st, _ = _owner_store_for_viewer(owner_id, _user_email(request.state.session))
    clean_rel = rel_path.replace("\\", "/")
    resolved = (st.uploads_dir / clean_rel).resolve()
    if st.uploads_dir.resolve() not in resolved.parents:
        raise HTTPException(status_code=400, detail="Invalid path")
    if not resolved.exists():
        remote_folder = f"{DRIVE_PHOTOS_DIR}/{clean_rel.rsplit('/', 1)[0]}" if "/" in clean_rel else DRIVE_PHOTOS_DIR
        remote_name = clean_rel.rsplit("/", 1)[-1]
        fetched = st.fetch_remote_file_to_cache(resolved, remote_folder, remote_name)
        if not fetched:
            raise HTTPException(status_code=404, detail="Image not found")
    return FileResponse(str(resolved))


@app.get("/api/shared/{owner_id}/snapshot")
def api_shared_snapshot(
    request: Request, owner_id: str, fmt: str = Query(default="html", pattern="^(html|pdf|csv)$")
) -> Response:
    st, access = _owner_store_for_viewer(owner_id, _user_email(request.state.session))
    groups = st.list_grouped_inventory(include_zero=False)
    settings = st.get_settings()
    stamp = date.today().strftime("%Y%m%d")
    label = f"All Stockists ({access['business_name']})"
    if fmt == "html":
        return HTMLResponse(content=generate_inventory_snapshot_html(groups, settings, label))
    if fmt == "pdf":
        return Response(content=generate_inventory_snapshot_pdf(groups, settings, label), media_type="application/pdf")
    return Response(content=generate_inventory_csv(groups), media_type="text/csv; charset=utf-8")


# ---------- Frontend SPA & Separate /shared Page ----------

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/shared")
def shared_page() -> FileResponse:
    p = STATIC_DIR / "shared.html"
    if not p.exists():
        raise HTTPException(status_code=500, detail="Missing static/shared.html")
    return FileResponse(str(p))


@app.get("/privacy", response_class=HTMLResponse)
def privacy_page() -> HTMLResponse:
    return HTMLResponse(
        """<!doctype html><html lang="en"><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>Privacy Policy — Inventory Manager</title>
        <style>body{font-family:system-ui,sans-serif;max-width:680px;margin:40px auto;padding:0 16px;line-height:1.6;color:#0f172a}</style>
        </head><body><h1>Privacy Policy — Inventory Manager</h1>
        <p>This is a multi-workspace inventory and billing web application (Company &rarr; Stockist &rarr; Party).</p>
        <p>Each user's data is isolated in their own Google Drive. This app requests the <code>drive.file</code> scope only to read and write stock records, bill photos, and Estimated Bill PDFs it creates inside its own folder. No data is sold or shared with third parties.</p>
        <p>Invoice photos submitted for OCR extraction are sent to the configured AI provider (Google Gemini API) solely to extract structured line items for review.</p>
        </body></html>"""
    )


@app.get("/sw.js")
def service_worker() -> FileResponse:
    p = STATIC_DIR / "sw.js"
    if not p.exists():
        raise HTTPException(status_code=404, detail="Missing static/sw.js")
    return FileResponse(
        str(p),
        media_type="application/javascript",
        headers={
            "Service-Worker-Allowed": "/",
            "Cache-Control": "no-cache",
        },
    )


@app.get("/favicon.ico")
def favicon() -> FileResponse:
    p = STATIC_DIR / "icons" / "icon-192.png"
    if not p.exists():
        raise HTTPException(status_code=404, detail="Missing icon")
    return FileResponse(
        str(p),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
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
