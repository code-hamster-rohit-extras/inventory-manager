"""Fit a change to a workspace that somebody else changed at the same moment.

Two servers (or a phone and a desktop) can save at once. Every server replays all events in the same
order, so each rule here depends only on the state and the event, and every server ends up with the
same result. When nobody else was writing, a rule returns the change exactly as it was made.
"""
from __future__ import annotations

import itertools
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from ..domain.billing import balances
from ..domain.values import round_money
from .rules import (
    bill_items,
    credit_items,
    edit_movements,
    fill_gaps,
    lot_balance,
    return_movements,
    same_id,
    used_by,
    void_movements,
)
from .state import TABLES, State, current_id, find, number_suffix

Payload = dict[str, Any]

_TABLE_OF = {id_field: table for table, id_field in TABLES.items()}

# Bill fields that an edit replaces. Everything else on the bill is kept as it is at that moment.
EDITABLE_BILL_FIELDS = (
    "party_id", "bill_date", "tax_mode", "subtotal", "bonus_total", "discount_total", "tax_total", "net_total", "notes", "updated_at",
)


def reconcile(state: State, kind: str, payload: Payload, uid: int) -> Payload | None:
    """The change as it applies to ``state``, or None when it no longer makes sense."""
    payload = _restore_deleted(state, _follow_aliases(state, payload))
    rule = _RULES.get(kind)
    return rule(state, payload, itertools.count(uid)) if rule else payload


# ---------- The same request saved twice ----------

def link_repeat(state: State, kind: str, payload: Payload, first_ref: Any) -> None:
    """The answer to a save was lost, the user pressed the button again, and both attempts got through.

    The second one is left out. The user may already have worked with the ids it returned, so from now
    on they stand for the records of the first attempt.
    """
    pairs: list[tuple[str, Any, Any]] = []  # (id field, id of the repeat, id of the original)

    def match(id_field: str, repeats: list[Payload], originals: list[Payload]) -> None:
        pairs.extend((id_field, repeat[id_field], original[id_field]) for repeat, original in zip(repeats, originals, strict=False))

    if kind == "sale_created" and (bill := find(state, "sale_bills", first_ref)):
        match("bill_id", [payload["bill"]], [bill])
        match("sale_item_id", payload["items"], bill_items(state, bill["bill_id"]))
        pairs += [
            ("reverses_payment_id", repeat["payment_id"], original["payment_id"])
            for repeat, original in zip(payload["bill"]["payments"], bill["payments"], strict=False)
        ]
    elif kind == "intake_committed" and (doc := find(state, "source_documents", first_ref)):
        match("doc_id", [payload["doc"]], [doc])
        lots = [lot for lot in state["stock_lots"].values() if same_id(lot["source_doc_id"], doc["doc_id"])]
        match("lot_id", payload["lots"], sorted(lots, key=lambda lot: int(lot["lot_id"])))
    elif kind == "payment_recorded" and (bill := find(state, "sale_bills", first_ref)):
        fields = ("amount", "date", "method", "reference", "note", "kind", "reverses_payment_id")
        entry = payload["payment"]
        pairs += [
            ("reverses_payment_id", entry["payment_id"], other["payment_id"])
            for other in bill["payments"] if all(other.get(field) == entry.get(field) for field in fields)
        ][-1:]
    elif kind == "catalog_saved":
        pairs.append((payload["id_col"], payload["record"][payload["id_col"]], first_ref))
    for id_field, repeated, original in pairs:
        if not same_id(repeated, original):
            state["aliases"].setdefault(id_field, {})[str(repeated)] = original


def introduced_records(state: State, payload: Payload) -> Payload:
    """Contacts and products that came with a change. They are kept even if the change itself is left
    out, because later changes from the same device may use them."""
    merged = _merge_new_records(state, payload)
    return {key: merged[key] for key in ("new_entities", "new_or_updated_products")}


# ---------- The same name added twice ----------

def _follow_aliases(state: State, node: Any) -> Any:
    """Replace ids of records that were merged into an existing record."""
    if not state["aliases"]:
        return node
    if isinstance(node, list):
        return [_follow_aliases(state, entry) for entry in node]
    if not isinstance(node, dict):
        return node
    return {
        key: value if key == "extra_fields"
        else _follow_aliases(state, value) if isinstance(value, (dict, list))
        else current_id(state, key, value)
        for key, value in node.items()
    }


def _references(node: Any, id_fields: Iterable[str]) -> Iterator[tuple[str, str]]:
    """Every (id field, id) that a change mentions."""
    if isinstance(node, list):
        for entry in node:
            yield from _references(entry, id_fields)
    elif isinstance(node, dict):
        for key, value in node.items():
            if key in id_fields:
                yield key, str(value)
            elif key != "extra_fields":
                yield from _references(value, id_fields)


def _restore_deleted(state: State, payload: Payload) -> Payload:
    """Bring back contacts and products that somebody deleted at the moment this change was using them."""
    deleted = state["deleted"]
    needed = sorted({(id_field, key) for id_field, key in _references(payload, deleted) if key in deleted[id_field]})
    for id_field, key in needed:
        record, table = deleted[id_field].pop(key), _TABLE_OF[id_field]
        if existing := _namesake(state, table, id_field, record):
            state["aliases"].setdefault(id_field, {})[key] = existing[id_field]
        else:
            state[table][key] = record
    return _follow_aliases(state, payload) if needed else payload


def _namesake(state: State, table: str, id_field: str, record: Payload) -> Payload | None:
    return next(
        (row for row in state[table].values()
         if row.get("normalized_name") == record.get("normalized_name") and row[id_field] != record[id_field]),
        None,
    )


def _merge_new_records(state: State, payload: Payload) -> Payload:
    """Use the existing stockist, party, company or product when another device has just added the same one."""
    def fit(table: str, id_field: str, record: Payload) -> Payload:
        existing = state[table].get(str(record[id_field]))
        if existing is None and (existing := _namesake(state, table, id_field, record)):
            state["aliases"].setdefault(id_field, {})[str(record[id_field])] = existing[id_field]
        return fill_gaps(existing, record) if existing else record

    entities = [[table, id_field, fit(table, id_field, record)] for table, id_field, record in payload.get("new_entities") or []]
    products = [fit("products", "product_id", record) for record in payload.get("new_or_updated_products") or []]
    merged = {**payload, "new_entities": entities, "new_or_updated_products": products}
    return _follow_aliases(state, merged)


# ---------- The same document number given out twice ----------

def _renumber(state: State, payload: Payload, counter: str, document_key: str, field: str) -> Payload:
    """The change that comes first keeps the number; the other document takes the next free one."""
    taken = int(state["counters"][counter])
    document = payload[document_key]
    old = document[field]
    if number_suffix(old) > taken:
        return payload
    new = f"{old.rsplit('-', 1)[0]}-{taken + 1:04d}"
    document = {**document, field: new, "renumbered_from": old}
    if document.get("pdf_rel_path"):
        document["pdf_rel_path"] = document["pdf_rel_path"].replace(old, new)
    moves = [{**move, "reason": move["reason"].replace(old, new)} for move in payload["movements"]]
    return {**payload, document_key: document, "movements": moves, "counters": {counter: taken + 1}}


# ---------- Rules per kind of change ----------

def _bill(state: State, payload: Payload) -> Payload | None:
    return state["sale_bills"].get(str(payload["bill_id"]))


def _sale_created(state: State, payload: Payload, _ids: Iterator[int]) -> Payload:
    return _renumber(state, _merge_new_records(state, payload), "bill_number", "bill", "bill_number")


def _sale_modified(state: State, payload: Payload, ids: Iterator[int]) -> Payload | None:
    current = _bill(state, payload["bill"])
    if current is None or current.get("is_void") or current.get("credit_notes"):
        return None
    payload = _merge_new_records(state, payload)
    revision = int(current.get("revision_no") or 1) + 1
    entry = {**payload["bill"]["modification_log"][-1], "revision_no": revision}
    bill = {
        **current,
        **{field: payload["bill"][field] for field in EDITABLE_BILL_FIELDS},
        "revision_no": revision,
        "modification_log": [*(current.get("modification_log") or []), entry],
    }
    old_items = bill_items(state, bill["bill_id"])
    moves = edit_movements(bill, old_items, payload["items"], entry["reason"], bill["updated_at"], ids)
    return {**payload, "bill": bill, "movements": moves}


def _sale_voided(state: State, payload: Payload, ids: Iterator[int]) -> Payload | None:
    bill = _bill(state, payload)
    if bill is None or bill.get("is_void"):
        return None
    return {**payload, "movements": void_movements(state, bill, payload["void_reason"], payload["updated_at"], ids)}


def _sale_return(state: State, payload: Payload, ids: Iterator[int]) -> Payload | None:
    bill = _bill(state, payload)
    if bill is None or bill.get("is_void"):
        return None
    lines = credit_items(state, bill, payload["credit_note"]["items"], clamp=True)
    if not lines:
        return None
    note = {**payload["credit_note"], "items": lines, "amount": round_money(sum(line["credit_amount"] for line in lines))}
    payload = {**payload, "credit_note": note, "movements": return_movements(state, bill, note, ids)}
    return _renumber(state, payload, "credit_note_no", "credit_note", "cn_number")


def _payment(state: State, payload: Payload, _ids: Iterator[int]) -> Payload | None:
    bill = _bill(state, payload)
    if bill is None:
        return None
    entry = payload["payment"]
    reversed_id = entry.get("reverses_payment_id")
    if reversed_id and any(other.get("reverses_payment_id") == reversed_id for other in bill["payments"]):
        return None
    if entry.get("kind") == "refund":
        amount = min(-entry["amount"], balances(bill)["refund_due"])
        if amount <= 0:
            return None
        payload = {**payload, "payment": {**entry, "amount": -amount}}
    return payload


def _lot_modified(state: State, payload: Payload, _ids: Iterator[int]) -> Payload | None:
    lot = state["stock_lots"].get(str(payload["lot"]["lot_id"]))
    if lot is None:
        return None
    payload = _merge_new_records(state, payload)
    move = payload.get("movement")
    if move and move["movement_type"] == "WRITE_OFF":
        qty = min(-move["qty_delta"], lot_balance(state, lot["lot_id"]))
        if qty <= 0:
            return None
        move = {**move, "qty_delta": -qty, "loss_value": round_money(qty * float(move.get("unit_cost") or 0))}
    log = [*(lot.get("modification_log") or []), payload["log_entry"]]
    return {**payload, "lot": {**lot, **payload["patch"], "modification_log": log}, "movement": move}


def _catalog_saved(state: State, payload: Payload, _ids: Iterator[int]) -> Payload:
    table, id_field, record = payload["table_key"], payload["id_col"], payload["record"]
    current = state[table].get(str(record[id_field]))
    if current is not None:
        return {**payload, "record": {**current, **(payload.get("patch") or record)}}
    if "patch" not in payload and (existing := _namesake(state, table, id_field, record)):
        state["aliases"].setdefault(id_field, {})[str(record[id_field])] = existing[id_field]
        return {**payload, "record": {**record, **{key: value for key, value in existing.items() if value}}}
    return payload


def _catalog_deleted(state: State, payload: Payload, _ids: Iterator[int]) -> Payload | None:
    table, record_id = payload["table_key"], payload["id_val"]
    return payload if str(record_id) in state[table] and not used_by(state, table, record_id) else None


_RULES: dict[str, Callable[[State, Payload, Iterator[int]], Payload | None]] = {
    "intake_committed": lambda state, payload, _ids: _merge_new_records(state, payload),
    "sale_created": _sale_created,
    "sale_modified": _sale_modified,
    "sale_voided": _sale_voided,
    "sale_return_recorded": _sale_return,
    "payment_recorded": _payment,
    "lot_modified": _lot_modified,
    "catalog_saved": _catalog_saved,
    "catalog_deleted": _catalog_deleted,
}
