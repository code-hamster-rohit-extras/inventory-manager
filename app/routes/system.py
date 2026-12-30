"""Health, sync, settings, dashboard figures and backups."""
from __future__ import annotations

import json
import zlib
from typing import Annotated, Any

from fastapi import APIRouter, File, Query, Request, Response, UploadFile

from .. import clock, config, security
from ..errors import InvalidInput
from . import deps
from .deps import RequestKey, Workspace
from .schemas import BackupName, Settings

router = APIRouter(prefix="/api")

MAX_BACKUP_BYTES = 300_000_000


@router.get("/health")
def health(request: Request) -> dict[str, Any]:
    """Public: says that the server is running, and nothing about anybody's data."""
    return {
        "status": "ok",
        "runtime": "vercel-serverless" if config.IS_VERCEL else "standard",
        "sync_write_through": config.SYNC_WRITE_THROUGH,
        "gdrive_connected": deps.tenants(request).master_drive is not None,
        "configured": not security.setup_problem(),
    }


@router.get("/status")
def workspace_status(store: Workspace) -> dict[str, Any]:
    """What the header, the home page and the intake form need to know."""
    sales, usage = store.list_sale_bills(limit=0)["summary"], store.get_ai_spend_summary()
    return {
        "storage": store.get_sync_status(),
        "today": clock.today().isoformat(),
        "ai": {
            "gemini_configured": bool(config.GEMINI_API_KEY),
            "gemini_models": config.GEMINI_MODELS,
            "openai_fallback_enabled": config.ENABLE_OPENAI_FALLBACK,
            "openai_model": config.OPENAI_MODEL,
            "openai_lifetime_cap_usd": config.OPENAI_LIFETIME_BUDGET_USD,
            "openai_spent_usd": usage["openai_spent_usd"],
            "usage_by_provider": usage["by_provider"],
        },
        "limits": {"upload_bytes": config.MAX_UPLOAD_BYTES, "upload_files": config.MAX_UPLOAD_FILES},
        "stats": {
            "active_products": store.get_active_product_count(),
            "sales_count": sales["count"],
            "total_billed": sales["total_billed"],
            "total_due": sales["total_due"],
            "total_refund_due": sales["total_refund_due"],
        },
    }


@router.get("/sync/status")
def sync_status(store: Workspace) -> dict[str, Any]:
    return store.get_sync_status()


@router.post("/sync/now")
def sync_now(store: Workspace) -> dict[str, Any]:
    store.sync_now(compact=True)
    return {"ok": True, "sync": store.get_sync_status()}


@router.get("/meta")
def meta(store: Workspace) -> dict[str, Any]:
    return store.get_meta()


@router.put("/settings")
def update_settings(store: Workspace, body: Settings) -> dict[str, str]:
    return store.update_settings(body.model_dump(exclude_none=True))


@router.get("/analytics")
def analytics(
    store: Workspace,
    stockist_id: int | None = None,
    low_stock: Annotated[float, Query(ge=0, le=1_000_000)] = 10,
    expiring_days: Annotated[int, Query(ge=1, le=3650)] = 90,
    months: Annotated[int, Query(ge=0, le=120)] = 12,
) -> dict[str, Any]:
    return store.get_analytics(stockist_id, low_stock, expiring_days, months)


# ---------- Backups ----------

@router.get("/backup/export")
def export_backup(store: Workspace) -> Response:
    content = json.dumps(store.export_backup_data(), ensure_ascii=False, separators=(",", ":"))
    name = f"inventory_backup_{clock.today():%Y%m%d}.json"
    return Response(content, media_type="application/json", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/backup/daily")
def daily_backups(store: Workspace) -> list[dict[str, Any]]:
    """The copies that the app puts into the user's Drive every day."""
    return store.list_backups()


@router.post("/backup/restore")
def restore_backup(store: Workspace, file: Annotated[UploadFile, File()], key: RequestKey) -> dict[str, Any]:
    return {"ok": True, "restored": store.restore_backup(_read_backup(file.file.read()), key)}


@router.post("/backup/restore-daily")
def restore_daily_backup(store: Workspace, body: BackupName, key: RequestKey) -> dict[str, Any]:
    return {"ok": True, "restored": store.restore_backup(_read_backup(store.read_backup(body.name)), key)}


def _read_backup(content: bytes) -> Any:
    try:
        if content.startswith(b"\x1f\x8b"):  # the browser compresses the file before sending it
            unpacker = zlib.decompressobj(16 + zlib.MAX_WBITS)
            content = unpacker.decompress(content, MAX_BACKUP_BYTES)
            if unpacker.unconsumed_tail:
                content = b""
        return json.loads(content.decode("utf-8-sig"))
    except (ValueError, zlib.error, RecursionError) as exc:
        raise InvalidInput("This is not a backup file of this app.") from exc
