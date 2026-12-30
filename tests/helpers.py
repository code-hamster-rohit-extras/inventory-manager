"""Short ways to put data into a store."""
from __future__ import annotations

import io
from typing import Any

from PIL import Image

from app.store import InventoryStore


def add_stock(store: InventoryStore, product: str = "Paracetamol 650", qty: float = 100, **fields: Any) -> dict[str, Any]:
    """Save a bill with one product. Returns {"lot_id", "stockist_id", "doc_id", "product_id"}."""
    header = {
        "stockist_name": fields.pop("stockist", "Raj Medical"), "company_name": fields.pop("company", "Cipla"),
        "bill_no": fields.pop("bill_no", ""), "bill_date": "2026-12-01",
    }
    item = {
        "product_name": product, "qty": qty, "batch_no": "B1", "expiry_date": "12/2030", "purchase_rate": 10, "mrp": 20, "sale_rate": 15,
        "gst_pct": 12, **fields,
    }
    result = store.commit_intake({**header, "items": [item]})
    return {"stockist_id": result["stockist_id"], "doc_id": result["doc_id"], **result["items"][0]}


def sell(store: InventoryStore, lot: dict[str, Any], qty: float = 1, party: str = "Dr Sharma", **fields: Any) -> dict[str, Any]:
    line = {"lot_id": lot["lot_id"], "qty": qty, **{key: fields.pop(key) for key in ("ptr", "mrp", "gst_pct", "discount_pct", "bonus_pct") if key in fields}}
    return store.create_sale_bill({
        "stockist_id": lot["stockist_id"], "party_name": party, "bill_date": "2026-12-15", "items": [line], **fields,
    })


def give_back(store: InventoryStore, bill: dict[str, Any], qty: float, condition: str = "SALEABLE") -> dict[str, Any]:
    item_id = bill["items"][0]["sale_item_id"]
    return store.create_sale_return(bill["bill_id"], [{"sale_item_id": item_id, "qty": qty, "condition": condition}], "unsold")


def without_volatile(store: InventoryStore) -> dict[str, Any]:
    """State for comparing two servers."""
    return {key: value for key, value in store._state.items() if key != "snapshot_event_seq"}


# ---------- Through the web API ----------

INTAKE = {
    "stockist_name": "Raj Medical", "company_name": "Cipla", "bill_no": "INV-1", "bill_date": "2026-12-01",
    "items": [{
        "product_name": "Paracetamol 650", "qty": 100, "batch_no": "B1", "expiry_date": "12/2030", "purchase_rate": 10, "mrp": 20,
        "sale_rate": 15, "gst_pct": 12,
    }],
}


def take_in(client: Any, **item: Any) -> dict[str, Any]:
    response = client.post("/api/intake/commit", json={**INTAKE, "allow_duplicate": True, "items": [{**INTAKE["items"][0], **item}]})
    assert response.status_code == 200, response.text
    return response.json()


def bill_for(intake: dict[str, Any], qty: float = 1, **fields: Any) -> dict[str, Any]:
    line = {"lot_id": intake["items"][0]["lot_id"], "qty": qty}
    return {"stockist_id": intake["stockist_id"], "party_name": "Dr Sharma", "bill_date": "2026-12-15", "items": [line], **fields}


# ---------- Photos and the AI ----------

AI_ANSWER = {
    "company_name": " Cipla  Ltd ", "stockist_name": "Raj Medical", "bill_no": "INV/7", "bill_date": "05-12-2026", "grand_total": "1,120.00",
    "extra_fields": [{"key": "GSTIN", "value": "27AAAAA0000A1Z5"}],
    "items": [{
        "product_name": "Dolo 650", "qty": "10", "purchase_rate": "Rs. 100.00", "gst_pct": "12%", "mrp": 150, "batch_no": "D1",
        "expiry_date": "05/27", "line_total": 1120, "confidence": "HIGH", "extra_fields": {"Mfg": "05/25"},
    }],
}


def photo(size=(40, 30), kind="JPEG", mode="RGB", **options):
    buffer = io.BytesIO()
    Image.new(mode, size, options.pop("color", "white")).save(buffer, kind, **options)
    return buffer.getvalue()
