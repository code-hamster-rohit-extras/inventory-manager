"""Estimated bills: create, change, payments, returns, register."""
from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Query, Response

from .. import clock
from ..documents.bill_pdf import bill_pdf
from ..documents.sheets import register_csv
from ..store import InventoryStore
from ..store.engine import FileCopy
from .deps import CurrentUser, RequestKey, Workspace
from .schemas import BillEdit, NewBill, Payment, Reason, SaleReturn
from .stock import SearchText

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/sales")

PDF_FOLDER = "bills"  # in Drive

Day = Annotated[str, Query(pattern=r"^(\d{4}-\d{2}-\d{2})?$")]


def _with_pdf_copy(store: InventoryStore, bill: dict[str, Any]) -> dict[str, Any]:
    """Bring the PDF in Drive up to date. The bill is saved already, so a problem here is only a warning."""
    try:
        folder, _, name = (bill.get("pdf_rel_path") or f"{bill['bill_number']}.pdf").replace("\\", "/").rpartition("/")
        content = bill_pdf(bill, store.get_settings())
        failed = store.store_files([
            FileCopy(f"bills/{folder}/{name}", f"{PDF_FOLDER}/{folder}".rstrip("/"), name, content, "application/pdf", overwrite=True),
        ])
    except Exception:
        log.exception("The PDF of %s could not be made", bill["bill_number"])
        failed = [bill["bill_number"]]
    warnings = ["The bill is saved, but its PDF copy could not be put into Google Drive."] if failed else []
    return {**bill, "warnings": warnings}


def pdf_response(store: InventoryStore, bill_id: int) -> Response:
    bill = store.get_sale_bill(bill_id)
    name = f"{bill['bill_number']}_ESTIMATED_BILL.pdf"
    return Response(
        bill_pdf(bill, store.get_settings()), media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"'},
    )


# ---------- Register ----------

@router.get("")
def list_bills(
    store: Workspace,
    stockist_id: int | None = None, party_id: int | None = None, status: Annotated[str, Query(max_length=20)] = "",
    date_from: Day = "", date_to: Day = "", search: SearchText = "",
    limit: Annotated[int | None, Query(ge=0, le=5000)] = None, offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    return store.list_sale_bills(stockist_id, party_id, status, date_from, date_to, search, limit, offset)


@router.get("/export/csv")
def export_register(
    store: Workspace,
    stockist_id: int | None = None, party_id: int | None = None, status: Annotated[str, Query(max_length=20)] = "",
    date_from: Day = "", date_to: Day = "", search: SearchText = "",
) -> Response:
    bills = store.list_sale_bills(stockist_id, party_id, status, date_from, date_to, search)["bills"]
    name = f"sale_register_{clock.today():%Y%m%d}.csv"
    return Response(
        register_csv(bills), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/{bill_id}")
def get_bill(store: Workspace, bill_id: int) -> dict[str, Any]:
    return store.get_sale_bill(bill_id)


@router.get("/{bill_id}/pdf")
def get_bill_pdf(store: Workspace, bill_id: int) -> Response:
    return pdf_response(store, bill_id)


# ---------- Changes ----------

@router.post("")
def create_bill(store: Workspace, user: CurrentUser, body: NewBill, key: RequestKey) -> dict[str, Any]:
    return _with_pdf_copy(store, store.create_sale_bill(body.model_dump(), user.name, key))


@router.put("/{bill_id}")
def edit_bill(store: Workspace, user: CurrentUser, bill_id: int, body: BillEdit, key: RequestKey) -> dict[str, Any]:
    return _with_pdf_copy(store, store.modify_sale_bill(bill_id, body.model_dump(exclude_none=True), user.name, key))


@router.post("/{bill_id}/void")
def void_bill(store: Workspace, user: CurrentUser, bill_id: int, body: Reason, key: RequestKey) -> dict[str, Any]:
    return _with_pdf_copy(store, store.void_sale_bill(bill_id, body.reason, user.name, key))


@router.post("/{bill_id}/returns")
def return_goods(store: Workspace, user: CurrentUser, bill_id: int, body: SaleReturn, key: RequestKey) -> dict[str, Any]:
    items = [item.model_dump() for item in body.items]
    return _with_pdf_copy(store, store.create_sale_return(bill_id, items, body.reason, user.name, key))


@router.post("/{bill_id}/payments")
def record_payment(store: Workspace, user: CurrentUser, bill_id: int, body: Payment, key: RequestKey) -> dict[str, Any]:
    return _with_pdf_copy(store, store.record_bill_payment(
        bill_id, body.amount, body.date, body.method, body.reference, body.note, user.name, body.allow_excess, key,
    ))


@router.post("/{bill_id}/refunds")
def record_refund(store: Workspace, user: CurrentUser, bill_id: int, body: Payment, key: RequestKey) -> dict[str, Any]:
    return _with_pdf_copy(store, store.record_refund(
        bill_id, body.amount, body.date, body.method, body.reference, body.note, user.name, key,
    ))


@router.post("/{bill_id}/payments/{payment_id}/reverse")
def reverse_payment(
    store: Workspace, user: CurrentUser, bill_id: int, payment_id: int, body: Reason, key: RequestKey,
) -> dict[str, Any]:
    return _with_pdf_copy(store, store.reverse_bill_payment(bill_id, payment_id, body.reason, user.name, key))
