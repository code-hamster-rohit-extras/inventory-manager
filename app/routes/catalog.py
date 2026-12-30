"""Master lists: companies, stockists, parties and products."""
from __future__ import annotations

from enum import StrEnum
from typing import Any

from fastapi import APIRouter

from .deps import RequestKey, Workspace
from .schemas import ContactDetails, ProductDetails

router = APIRouter(prefix="/api/catalog")


class ContactTable(StrEnum):
    companies = "companies"
    stockists = "stockists"
    parties = "parties"


class CatalogTable(StrEnum):
    companies = "companies"
    stockists = "stockists"
    parties = "parties"
    products = "products"


@router.post("/products")
def add_product(store: Workspace, body: ProductDetails, key: RequestKey) -> dict[str, Any]:
    return store.save_product(body.name, body.model_dump(exclude_unset=True), request_id=key)


@router.put("/products/{product_id}")
def edit_product(store: Workspace, product_id: int, body: ProductDetails, key: RequestKey) -> dict[str, Any]:
    return store.save_product(body.name, body.model_dump(exclude_unset=True), product_id, request_id=key)


@router.post("/{table}")
def add_contact(store: Workspace, table: ContactTable, body: ContactDetails, key: RequestKey) -> dict[str, Any]:
    return store.save_contact(table.value, body.name, body.model_dump(), request_id=key)


@router.put("/{table}/{record_id}")
def edit_contact(store: Workspace, table: ContactTable, record_id: int, body: ContactDetails, key: RequestKey) -> dict[str, Any]:
    return store.save_contact(table.value, body.name, body.model_dump(), record_id, request_id=key)


@router.delete("/{table}/{record_id}")
def delete_record(store: Workspace, table: CatalogTable, record_id: int) -> dict[str, bool]:
    store.delete_record(table.value, record_id)
    return {"ok": True}
