"""Shape of a workspace: one JSON document rebuilt from a snapshot plus the events written after it."""
from __future__ import annotations

import copy
import re
from typing import Any

from ..config import DEFAULT_BUSINESS_NAME
from ..domain.billing import refresh_payment_totals
from ..domain.values import expiry_month_end, parse_expiry
from .legacy import migrate_v1_state

SCHEMA_VERSION = 2

State = dict[str, Any]

# Only the numbers printed on bills and credit notes are still counted. The other counters belong to
# earlier versions, which numbered every record 1, 2, 3...; new records get their id from ids.py.
COUNTERS = (
    "bill_number", "credit_note_no",
    "company_id", "stockist_id", "party_id", "product_id", "doc_id", "image_id", "line_id", "lot_id",
    "bill_id", "sale_item_id", "payment_id", "movement_id", "usage_id",
)

TABLES = {  # dictionaries of records by id -> name of the id field
    "companies": "company_id",
    "stockists": "stockist_id",
    "parties": "party_id",
    "products": "product_id",
    "source_documents": "doc_id",
    "source_document_images": "image_id",
    "source_document_items": "line_id",
    "stock_lots": "lot_id",
    "sale_bills": "bill_id",
    "sale_bill_items": "sale_item_id",
}

DEFAULT_SETTINGS = {
    "business_name": "",
    "business_address": "",
    "business_phone": "",
    "business_gstin": "",
    "business_dl_no": "",
    "payment_footer": "This is an Estimated Bill issued for payment settlement.",
}

_BILL_DEFAULTS = {"payments": [], "credit_notes": [], "modification_log": [], "bonus_total": 0.0, "revision_no": 1, "tax_mode": "INTRA"}
_NUMBER_SUFFIX = re.compile(r"(\d+)$")


def empty_state(business_name: str = "") -> State:
    return {
        "schema_version": SCHEMA_VERSION,
        "last_event_seq": 0,
        "snapshot_event_seq": 0,
        "counters": dict.fromkeys(COUNTERS, 0),
        "settings": {**DEFAULT_SETTINGS, "business_name": business_name or DEFAULT_BUSINESS_NAME},
        **{table: {} for table in TABLES},
        "stock_movements": [],
        "ai_usage_log": [],
        "ai_usage_totals": {},
        "recent_requests": [],
        "dropped_events": [],
        "aliases": {},  # id field -> {id of a duplicate: id of the record it was merged into}
        "deleted": {},  # id field -> recently deleted contacts and products
        "updated_at": "",
    }


def current_id(state: State, id_field: str, record_id: Any) -> Any:
    """The id to use for a record that was saved twice and merged into the first one."""
    merged = state["aliases"].get(id_field, {})
    for _ in range(5):
        if str(record_id) not in merged:
            break
        record_id = merged[str(record_id)]
    return record_id


def find(state: State, table: str, record_id: Any) -> dict[str, Any] | None:
    """A record by an id that comes from a user, whose page may still show one that was merged since."""
    return state[table].get(str(current_id(state, TABLES[table], record_id)))


def load_state(raw: State, business_name: str = "") -> State:
    """Turn any stored snapshot (schema v1 or v2, old or new) into a complete current state."""
    if int(raw.get("schema_version") or 1) < SCHEMA_VERSION:
        raw = migrate_v1_state(raw)
    state = empty_state(business_name)
    settings = {**state["settings"], **(raw.get("settings") or {})}
    counters = {**state["counters"], **{key: int(value or 0) for key, value in (raw.get("counters") or {}).items()}}
    state.update(raw)
    state.update(schema_version=SCHEMA_VERSION, settings=settings, counters=counters)
    _repair(state)
    return state


def _repair(state: State) -> None:
    """Fix what older versions could leave behind, so that every reader can rely on the data."""
    counters = state["counters"]
    for lot in state["stock_lots"].values():
        complete_lot(lot)
    for bill in state["sale_bills"].values():
        complete_bill(bill)
        counters["bill_number"] = max(counters["bill_number"], number_suffix(bill.get("bill_number")))
        for note in bill["credit_notes"]:
            counters["credit_note_no"] = max(counters["credit_note_no"], number_suffix(note.get("cn_number")))


def complete_lot(lot: dict[str, Any]) -> None:
    """Older versions stored "31/05/2027" or "MAY2027" as is and could not tell when it had expired."""
    if lot.get("expiry_norm") and expiry_month_end(lot["expiry_norm"]) is None:
        lot["expiry_norm"] = parse_expiry(lot["expiry_norm"]) or parse_expiry(lot.get("expiry_raw")) or lot["expiry_norm"]


def complete_bill(bill: dict[str, Any]) -> None:
    """Add what older versions did not store on a bill, and bring its payment totals up to date."""
    for key, default in _BILL_DEFAULTS.items():
        bill.setdefault(key, copy.copy(default))
    refresh_payment_totals(bill)


def number_suffix(document_number: str | None) -> int:
    """5 for "EB-2026-0005"."""
    match = _NUMBER_SUFFIX.search(document_number or "")
    return int(match.group(1)) if match else 0
