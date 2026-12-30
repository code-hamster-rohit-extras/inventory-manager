"""Stock on hand: list, batch history, corrections, write-offs and printable snapshots."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response

from .. import clock
from ..documents.sheets import stock_csv
from ..documents.stock_report import stock_html, stock_pdf
from ..store import InventoryStore
from .deps import CurrentUser, RequestKey, Workspace
from .schemas import LotEdit, StockAdjustment, WriteOff

router = APIRouter(prefix="/api")

SearchText = Annotated[str, Query(max_length=200)]
ReportFormat = Literal["html", "pdf", "csv"]


@router.get("/inventory")
def inventory(
    store: Workspace, stockist_id: int | None = None, search: SearchText = "", include_zero: bool = False, exclude_expired: bool = False,
) -> list[dict[str, Any]]:
    return store.list_grouped_inventory(stockist_id, search, include_zero, exclude_expired)


@router.get("/lots/{lot_id}/trace")
def lot_trace(store: Workspace, lot_id: int) -> dict[str, Any]:
    return store.get_lot_trace(lot_id)


@router.put("/lots/{lot_id}")
def edit_lot(store: Workspace, user: CurrentUser, lot_id: int, body: LotEdit, key: RequestKey) -> dict[str, Any]:
    return store.modify_lot(lot_id, body.model_dump(exclude_unset=True), user.name, key)


@router.post("/lots/{lot_id}/adjust")
def adjust_lot(store: Workspace, lot_id: int, body: StockAdjustment, key: RequestKey) -> dict[str, Any]:
    return store.adjust_lot_stock(lot_id, body.qty_delta, body.reason, key)


@router.post("/lots/{lot_id}/write-off")
def write_off_lot(store: Workspace, user: CurrentUser, lot_id: int, body: WriteOff, key: RequestKey) -> dict[str, Any]:
    return store.write_off_lot(lot_id, body.qty, body.reason_code, body.reason, user.name, key)


@router.get("/snapshot")
def snapshot(store: Workspace, fmt: ReportFormat = "html", stockist_id: int | None = None) -> Response:
    return stock_snapshot(store, fmt, stockist_id)


def stock_snapshot(store: InventoryStore, fmt: str, stockist_id: int | None = None, owner: str = "") -> Response:
    """The stock list as a file to print or to send. Also used by the page for viewers."""
    groups, settings = store.list_grouped_inventory(stockist_id), store.get_settings()
    stockist = next((row["name"] for row in store.get_meta()["stockists"] if row["stockist_id"] == stockist_id), "")
    scope = stockist or f"All stockists{f' ({owner})' if owner else ''}"
    if fmt == "csv":
        content, mime = stock_csv(groups), "text/csv; charset=utf-8"
    elif fmt == "pdf":
        content, mime = stock_pdf(groups, settings, scope), "application/pdf"
    else:
        content, mime = stock_html(groups, settings, scope), "text/html; charset=utf-8"
    name = f"inventory_snapshot_{clock.today():%Y%m%d}.{fmt}"
    return Response(content, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{name}"'})
