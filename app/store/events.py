"""Apply one event to a workspace state.

Event files written by earlier versions carry no ``uid``. They are applied exactly as they were
recorded, because the users of that version have already seen (and corrected) the outcome.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from ..domain.billing import refresh_payment_totals
from ..domain.values import round_money
from .legacy import migrated_payment, translate_v1_event
from .merge import introduced_records, link_repeat, reconcile
from .state import TABLES, State, complete_bill, complete_lot, load_state

log = logging.getLogger(__name__)

Payload = dict[str, Any]

REQUESTS_TO_REMEMBER = 300
DROPPED_TO_REMEMBER = 50
DELETED_TO_REMEMBER = 100
AI_LOG_LIMIT = 500


def apply_event(state: State, event: dict[str, Any]) -> bool:
    """Change ``state`` in place. Returns False when the event was left out because it no longer applies."""
    event = translate_v1_event(event)
    kind, payload, request_id = event["type"], event["payload"], event.get("request_id")
    handler = _HANDLERS.get(kind)
    applied = False
    if handler is None:
        log.warning("Skipping event %s of unknown type %r (written by a newer version?)", event["event_id"], kind)
    elif request_id and (first := find_request(state, request_id)):
        link_repeat(state, kind, payload, first["ref"])
    else:
        if "uid" in event:
            fitted = reconcile(state, kind, payload, int(event["uid"]))
        else:
            fitted = None if _would_overwrite(state, kind, payload) else payload
        if fitted is not None:
            handler(state, fitted)
            applied = True
    if applied and request_id:
        state["recent_requests"].append({"id": request_id, "ref": event.get("ref")})
        del state["recent_requests"][:-REQUESTS_TO_REMEMBER]
    if not applied:
        if "uid" in event:
            _add_shared(state, introduced_records(state, payload))
        state["dropped_events"].append({"event_id": event["event_id"], "type": kind, "timestamp": event["timestamp"]})
        del state["dropped_events"][:-DROPPED_TO_REMEMBER]
    state["last_event_seq"] = max(int(state["last_event_seq"]), int(event["seq"]))
    state["updated_at"] = max(state.get("updated_at") or "", event["timestamp"])
    return applied


def find_request(state: State, request_id: str) -> dict[str, Any] | None:
    """What an earlier attempt with the same request id produced (a double tap, or a retry after a timeout)."""
    return next((entry for entry in reversed(state["recent_requests"]) if entry["id"] == request_id), None)


def _would_overwrite(state: State, kind: str, payload: Payload) -> bool:
    """Older versions numbered records 1, 2, 3... so two devices could give the same id to different records."""
    record, id_field, table = {
        "intake_committed": (payload.get("doc"), "doc_id", "source_documents"),
        "sale_created": (payload.get("bill"), "bill_id", "sale_bills"),
    }.get(kind, (None, "", ""))
    return record is not None and str(record[id_field]) in state[table]


# ---------- Handlers ----------

def _put(state: State, table: str, id_field: str, records: list[Payload] | None) -> None:
    state[table].update({str(record[id_field]): record for record in records or []})


def _add_shared(state: State, payload: Payload) -> None:
    """The parts that most events have in common."""
    for table, id_field, record in payload.get("new_entities") or []:
        _put(state, table, id_field, [record])
    _put(state, "products", "product_id", payload.get("new_or_updated_products"))
    state["stock_movements"].extend(payload.get("movements") or [])
    for name, value in (payload.get("counters") or {}).items():
        state["counters"][name] = max(int(state["counters"].get(name) or 0), int(value))


def _settings_updated(state: State, payload: Payload) -> None:
    state["settings"].update(payload["updates"])


def _intake_committed(state: State, payload: Payload) -> None:
    _add_shared(state, payload)
    _put(state, "source_documents", "doc_id", [payload["doc"]])
    _put(state, "source_document_images", "image_id", payload.get("images"))
    _put(state, "source_document_items", "line_id", payload.get("lines"))
    for lot in payload.get("lots") or []:
        complete_lot(lot)
        _put(state, "stock_lots", "lot_id", [lot])


def _catalog_saved(state: State, payload: Payload) -> None:
    _put(state, payload["table_key"], payload["id_col"], [payload["record"]])


def _catalog_deleted(state: State, payload: Payload) -> None:
    table = payload["table_key"]
    if record := state[table].pop(str(payload["id_val"]), None):
        _remember_deleted(state, table, [record])


def _remember_deleted(state: State, table: str, records: list[Payload]) -> None:
    """Somebody else may be using these records at this moment; merge.py can then bring them back."""
    kept = state["deleted"].setdefault(TABLES[table], {})
    kept.update({str(record[TABLES[table]]): record for record in records})
    for key in list(kept)[:-DELETED_TO_REMEMBER]:
        del kept[key]


def _stock_adjusted(state: State, payload: Payload) -> None:
    state["stock_movements"].append(payload["movement"])


def _lot_modified(state: State, payload: Payload) -> None:
    _add_shared(state, payload)
    _put(state, "stock_lots", "lot_id", [payload["lot"]])
    if payload.get("movement"):
        state["stock_movements"].append(payload["movement"])


def _sale_created(state: State, payload: Payload) -> None:
    _add_shared(state, payload)
    _put(state, "sale_bills", "bill_id", [payload["bill"]])
    _put(state, "sale_bill_items", "sale_item_id", payload["items"])
    complete_bill(payload["bill"])


def _sale_modified(state: State, payload: Payload) -> None:
    bill_id = int(payload["bill"]["bill_id"])
    items = state["sale_bill_items"]
    for key in [key for key, item in items.items() if int(item["bill_id"]) == bill_id]:
        del items[key]
    _sale_created(state, payload)


def _payment_recorded(state: State, payload: Payload) -> None:
    if bill := state["sale_bills"].get(str(payload["bill_id"])):
        bill.setdefault("payments", []).append(payload["payment"])
        _touch(bill, payload)


def _payment_updated(state: State, payload: Payload) -> None:
    """Schema v1 replaced the running total; the ledger records the difference instead."""
    bill = state["sale_bills"].get(str(payload["bill_id"]))
    if bill and (change := round_money(float(payload["amount_paid"]) - float(bill.get("amount_paid") or 0))):
        state["counters"]["payment_id"] += 1
        source = {**payload, "bill_date": payload["updated_at"][:10]}
        bill.setdefault("payments", []).append(migrated_payment(state["counters"]["payment_id"], source, change))
        _touch(bill, payload)


def _sale_return_recorded(state: State, payload: Payload) -> None:
    _add_shared(state, payload)
    if bill := state["sale_bills"].get(str(payload["bill_id"])):
        bill.setdefault("credit_notes", []).append(payload["credit_note"])
        _touch(bill, payload)


def _sale_voided(state: State, payload: Payload) -> None:
    state["stock_movements"].extend(payload.get("movements") or [])
    if bill := state["sale_bills"].get(str(payload["bill_id"])):
        bill.update(is_void=1, void_reason=payload["void_reason"])
        _touch(bill, payload)


def _touch(bill: Payload, payload: Payload) -> None:
    refresh_payment_totals(bill)
    bill["updated_at"] = payload["updated_at"]


def _bill_pdf_moved(state: State, payload: Payload) -> None:
    if bill := state["sale_bills"].get(str(payload["bill_id"])):
        bill.update(pdf_rel_path=payload["pdf_rel_path"], updated_at=payload["updated_at"])


def _ai_usage_logged(state: State, payload: Payload) -> None:
    usage = state["ai_usage_log"]
    usage.append(payload["entry"])
    if len(usage) > AI_LOG_LIMIT:
        old, usage[:] = usage[:100], usage[100:]
        for entry in old:
            add_ai_usage(state["ai_usage_totals"], entry)


def add_ai_usage(totals: dict[str, Payload], entry: Payload) -> None:
    """Add one AI call to the per-provider totals."""
    row = totals.setdefault(entry["provider"], {
        "provider": entry["provider"], "calls": 0, "ok_calls": 0, "error_calls": 0,
        "input_tokens": 0, "output_tokens": 0, "total_cost_usd": 0.0,
    })
    row["calls"] += 1
    row["ok_calls"] += entry.get("status") == "OK"
    row["error_calls"] += entry.get("status") == "ERROR"
    row["input_tokens"] += int(entry.get("input_tokens") or 0)
    row["output_tokens"] += int(entry.get("output_tokens") or 0)
    row["total_cost_usd"] = round(row["total_cost_usd"] + float(entry.get("estimated_cost_usd") or 0), 6)


def _workspace_restored(state: State, payload: Payload) -> None:
    """Replace all data with a backup. Numbers already given out are never reused."""
    counters = state["counters"]
    restored = load_state(payload["state"])
    for name, value in counters.items():
        restored["counters"][name] = max(int(restored["counters"].get(name) or 0), int(value))
    for key in ("last_event_seq", "recent_requests", "dropped_events", "deleted"):
        restored[key] = state[key]
    for table in ("companies", "stockists", "parties", "products"):
        _remember_deleted(restored, table, [record for key, record in state[table].items() if key not in restored[table]])
    state.clear()
    state.update(restored)


_HANDLERS: dict[str, Callable[[State, Payload], None]] = {
    "update_settings": _settings_updated,
    "intake_committed": _intake_committed,
    "catalog_saved": _catalog_saved,
    "catalog_deleted": _catalog_deleted,
    "stock_adjusted": _stock_adjusted,
    "lot_modified": _lot_modified,
    "sale_created": _sale_created,
    "sale_modified": _sale_modified,
    "sale_pdf_updated": _bill_pdf_moved,
    "payment_recorded": _payment_recorded,
    "payment_updated": _payment_updated,
    "sale_return_recorded": _sale_return_recorded,
    "sale_voided": _sale_voided,
    "ai_usage_logged": _ai_usage_logged,
    "workspace_restored": _workspace_restored,
}
