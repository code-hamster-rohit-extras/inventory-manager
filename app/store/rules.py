"""What a change does to stock and credit.

These functions run when a user makes a change and again whenever it is replayed after somebody
else's simultaneous change. They may therefore depend on nothing but their arguments.
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from ..domain.billing import credit_for_return, returned_by_item
from ..domain.values import normalize_text, qty_text, round_money, round_qty
from ..errors import InvalidInput
from .state import State

Record = dict[str, Any]

# Records that must exist for as long as something points at them.
_USED_BY = {
    "companies": ("company_id", (("stock_lots", "stock"), ("source_documents", "intake records"), ("products", "products"))),
    "products": ("product_id", (("stock_lots", "stock"), ("source_document_items", "intake records"))),
    "stockists": ("stockist_id", (("stock_lots", "stock"), ("source_documents", "intake records"), ("sale_bills", "bills"))),
    "parties": ("party_id", (("sale_bills", "bills"),)),
}


def same_id(left: Any, right: Any) -> bool:
    return int(left or 0) == int(right or 0)


# ---------- Lookups ----------

def used_by(state: State, table: str, record_id: int) -> str:
    """What still points at a catalogue record ("stock", "bills"...), or "" when it can be deleted."""
    id_field, users = _USED_BY[table]
    for user_table, label in users:
        if any(same_id(row.get(id_field), record_id) for row in state[user_table].values()):
            return label
    if table == "companies":  # products from older versions know their company by name only
        name = normalize_text(state[table][str(record_id)]["name"])
        if any(not row.get("company_id") and normalize_text(row.get("manufacturer")) == name for row in state["products"].values()):
            return "products"
    return ""


def fill_gaps(existing: Record, incoming: Record) -> Record:
    """Complete a catalogue entry without overwriting anything that somebody entered."""
    merged = {**existing, **{key: value for key, value in incoming.items() if value and not existing.get(key)}}
    if "aliases" in incoming:
        known = existing.get("aliases") or []
        merged["aliases"] = [*known, *(name for name in incoming["aliases"] if name not in known)]
        merged["updated_at"] = incoming["updated_at"]
    return merged


def bill_items(state: State, bill_id: int) -> list[Record]:
    return sorted(
        (item for item in state["sale_bill_items"].values() if same_id(item["bill_id"], bill_id)),
        key=lambda item: int(item["sale_item_id"]),
    )


def lot_balances(state: State) -> dict[int, float]:
    """lot_id -> quantity in stock (the sum of its movements)."""
    totals: dict[int, float] = {}
    for move in state["stock_movements"]:
        lot_id = int(move["lot_id"])
        totals[lot_id] = totals.get(lot_id, 0.0) + float(move["qty_delta"])
    return {lot_id: round_qty(qty) for lot_id, qty in totals.items()}


def lot_balance(state: State, lot_id: int) -> float:
    return round_qty(sum(float(move["qty_delta"]) for move in state["stock_movements"] if same_id(move["lot_id"], lot_id)))


# ---------- Effects ----------

def movement(ids: Iterator[int], lot_id: int, kind: str, qty_delta: float, reason: str, now: str, **details: Any) -> Record:
    return {
        "movement_id": next(ids),
        "lot_id": int(lot_id),
        "movement_type": kind,
        "qty_delta": qty_delta,
        "source_doc_id": None,
        "sale_bill_id": None,
        "reason": reason,
        **details,
        "created_at": now,
    }


def write_off_movement(ids: Iterator[int], lot: Record, qty: float, code: str, note: str, now: str, **details: Any) -> Record:
    unit_cost = round_money(lot.get("purchase_rate"))
    return movement(
        ids, lot["lot_id"], "WRITE_OFF", -qty, f"[{code}] {note}", now,
        reason_code=code, unit_cost=unit_cost, loss_value=round_money(qty * unit_cost), **details,
    )


def void_movements(state: State, bill: Record, reason: str, now: str, ids: Iterator[int]) -> list[Record]:
    """Put back what the party still holds. Units that already came back on a credit note stay out."""
    returned = returned_by_item(bill)
    moves = []
    for item in bill_items(state, bill["bill_id"]):
        outstanding = round_qty(float(item["qty"]) - returned.get(int(item["sale_item_id"]), (0.0, 0.0))[0])
        if outstanding > 0:
            moves.append(movement(
                ids, item["lot_id"], "VOID_RETURN", outstanding, f"Voided {bill['bill_number']}: {reason}", now,
                sale_bill_id=int(bill["bill_id"]),
            ))
    return moves


def edit_movements(bill: Record, old: list[Record], new: list[Record], reason: str, now: str, ids: Iterator[int]) -> list[Record]:
    """Difference in stock per lot between two versions of a bill."""
    change: dict[int, float] = {}
    for sign, items in ((1, old), (-1, new)):
        for item in items:
            change[int(item["lot_id"])] = change.get(int(item["lot_id"]), 0.0) + sign * float(item["qty"])
    text = f"Modified {bill['bill_number']} (Rev #{int(bill['revision_no'])}): {reason}"
    return [
        movement(ids, lot_id, "EDIT_RETURN" if delta > 0 else "EDIT_OUT", delta, text, now, sale_bill_id=int(bill["bill_id"]))
        for lot_id, delta in ((lot_id, round_qty(raw)) for lot_id, raw in sorted(change.items()))
        if delta
    ]


def credit_items(state: State, bill: Record, requests: list[Record], *, clamp: bool = False) -> list[Record]:
    """Credit note lines for the requested returns.

    Returning more than was sold is an error, or is cut down to what is left when ``clamp`` is set
    (somebody else recorded a return of the same goods at the same moment).
    """
    sold = {int(item["sale_item_id"]): item for item in bill_items(state, bill["bill_id"])}
    returned = returned_by_item(bill)
    lines = []
    for request in requests:
        item = sold.get(int(request["sale_item_id"]))
        if item is None:
            if clamp:
                continue
            raise InvalidInput("One of the returned items is not on this bill. Refresh and try again.")
        item_id, sold_qty = int(item["sale_item_id"]), round_qty(item["qty"])
        already, credited = returned.get(item_id, (0.0, 0.0))
        left = round_qty(sold_qty - already)
        qty = round_qty(request["qty"])
        if qty > left and not clamp:
            raise InvalidInput(f"Cannot return {qty_text(qty)} of {item['product_name_snapshot']}; only {qty_text(left)} can still be returned.")
        qty = min(qty, left)
        if qty <= 0:
            continue
        amount = credit_for_return(float(item["line_total"]), sold_qty, already, credited, qty)
        returned[item_id] = (round_qty(already + qty), round_money(credited + amount))
        lines.append({
            "sale_item_id": item_id,
            "lot_id": int(item["lot_id"]),
            "product_name": item["product_name_snapshot"],
            "batch_no": item.get("batch_no_snapshot", ""),
            "qty": qty,
            "condition": request.get("condition") or "SALEABLE",
            "credit_amount": amount,
        })
    return lines


def return_movements(state: State, bill: Record, note: Record, ids: Iterator[int]) -> list[Record]:
    """Returned goods come back into stock; damaged or expired ones are written off straight away."""
    moves = []
    details = {"sale_bill_id": int(bill["bill_id"]), "recorded_by": note.get("recorded_by", "")}
    for line in note["items"]:
        condition, now = line["condition"], note["created_at"]
        moves.append(movement(
            ids, line["lot_id"], "SALE_RETURN", line["qty"], f"{note['cn_number']} ({condition}): {note['reason']}", now, **details,
        ))
        if condition != "SALEABLE":
            lot = state["stock_lots"].get(str(line["lot_id"])) or {"lot_id": line["lot_id"]}
            text = f"Returned on {note['cn_number']}: {note['reason']}"
            moves.append(write_off_movement(ids, lot, line["qty"], condition, text, now, **details))
    return moves
