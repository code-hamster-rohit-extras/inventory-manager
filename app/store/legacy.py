"""Schema v1 (suppliers were "parties", buyers were "doctors") -> v2 (stockists, parties)."""
from __future__ import annotations

import copy
from typing import Any

from ..clock import today, utc_now_iso
from ..domain.billing import refresh_payment_totals
from ..domain.values import round_money

_COUNTER_NAMES = {"party_id": "stockist_id", "doctor_id": "party_id"}


def migrate_v1_state(raw: dict[str, Any]) -> dict[str, Any]:
    """Convert a v1 snapshot. Keys that did not change are carried over as they are."""
    old = copy.deepcopy(raw)
    state = {key: value for key, value in old.items() if key not in ("parties", "doctors", "drive_meta")}
    state["schema_version"] = 2
    state["counters"] = {_COUNTER_NAMES.get(key, key): value for key, value in (old.get("counters") or {}).items()}
    state["stockists"] = {str(r["stockist_id"]): r for r in map(_supplier, (old.get("parties") or {}).values())}
    state["parties"] = {str(r["party_id"]): r for r in map(_buyer, (old.get("doctors") or {}).values())}
    state["source_documents"] = {key: _document(doc) for key, doc in (old.get("source_documents") or {}).items()}
    state["stock_lots"] = {key: _lot(lot) for key, lot in (old.get("stock_lots") or {}).items()}
    state["sale_bill_items"] = {key: _bill_item(item) for key, item in (old.get("sale_bill_items") or {}).items()}
    bills = {key: _bill(bill) for key, bill in (old.get("sale_bills") or {}).items()}
    payment_id = 0
    for bill in bills.values():
        if not bill["payments"] and round_money(bill.get("amount_paid")) > 0:
            payment_id += 1
            bill["payments"] = [migrated_payment(payment_id, bill, round_money(bill["amount_paid"]))]
        refresh_payment_totals(bill)
    state["sale_bills"] = bills
    state["counters"]["payment_id"] = payment_id
    return state


def translate_v1_event(event: dict[str, Any]) -> dict[str, Any]:
    """Rewrite one v1 event so that the normal v2 handlers can apply it."""
    if int(event.get("schema_version") or 1) >= 2:
        return event
    event = copy.deepcopy(event)
    payload = event["payload"]
    if event["type"] in ("intake_committed", "sale_created"):
        payload["new_entities"] = [_entity(*entry) for entry in payload.get("new_entities") or []]
        payload["counters"] = {_COUNTER_NAMES.get(key, key): value for key, value in (payload.get("counters") or {}).items()}
    if event["type"] == "intake_committed":
        payload["doc"] = _document(payload["doc"])
        payload["lots"] = [_lot(lot) for lot in payload.get("lots") or []]
    elif event["type"] == "sale_created":
        payload["bill"] = _bill(payload["bill"])
        payload["items"] = [_bill_item(item) for item in payload.get("items") or []]
    return event


def migrated_payment(payment_id: int, bill: dict[str, Any], amount: float) -> dict[str, Any]:
    """v1 kept only a running total per bill; v2 keeps a ledger, so the total becomes its first entry."""
    return {
        "payment_id": payment_id,
        "date": bill.get("bill_date") or today().isoformat(),
        "amount": amount,
        "method": "Cash/Other",
        "reference": "",
        "note": bill.get("payment_notes") or "Initial payment (migrated)",
        "recorded_by": "Owner",
        "is_reversal": False,
        "reverses_payment_id": None,
        "created_at": bill.get("updated_at") or bill.get("created_at") or utc_now_iso(),
    }


def _entity(table: str, id_field: str, record: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    if table == "parties":
        return "stockists", "stockist_id", _supplier(record)
    if table == "doctors":
        return "parties", "party_id", _buyer(record)
    return table, id_field, record


def _supplier(record: dict[str, Any]) -> dict[str, Any]:
    record["stockist_id"] = int(record.pop("party_id"))
    return record


def _buyer(record: dict[str, Any]) -> dict[str, Any]:
    record["party_id"] = int(record.pop("doctor_id"))
    return record


def _document(doc: dict[str, Any]) -> dict[str, Any]:
    doc["stockist_id"] = doc.pop("party_id", None)
    doc["stockist_name_raw"] = doc.pop("party_name_raw", "")
    return doc


def _lot(lot: dict[str, Any]) -> dict[str, Any]:
    lot["stockist_id"] = lot.pop("party_id", None)
    return lot


def _bill(bill: dict[str, Any]) -> dict[str, Any]:
    bill["stockist_id"], bill["party_id"] = bill.pop("party_id", None), bill.pop("doctor_id", None)
    bill.setdefault("bonus_total", 0.0)
    bill.setdefault("revision_no", 1)
    bill.setdefault("modification_log", [])
    bill["payments"] = list(bill.get("payments") or [])
    return bill


def _bill_item(item: dict[str, Any]) -> dict[str, Any]:
    if "ptr" not in item:
        item["ptr"] = round_money(item.pop("rate", 0))
    item.setdefault("bonus_pct", 0.0)
    item.setdefault("bonus_amount", 0.0)
    return item
