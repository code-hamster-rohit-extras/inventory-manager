"""Estimated bills: create, edit, payments, refunds, returns (credit notes) and voiding."""
from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Any

from .. import clock
from ..clock import utc_now_iso
from ..domain.billing import (
    RETURN_CONDITIONS,
    balances,
    gst_summary,
    line_amounts,
    payable,
    refresh_payment_totals,
    returned_by_item,
)
from ..domain.values import (
    clean_name,
    clean_text,
    expiry_status,
    money_text,
    normalize_text,
    parse_money,
    parse_percent,
    parse_qty,
    qty_text,
    require_date,
    round_money,
    round_qty,
    rupees,
    slugify,
)
from ..errors import Conflict, InvalidInput, NotFound
from .engine import Change, StoreEngine
from .ids import new_id
from .records import CONTACTS, NamedRecords, Record
from .rules import (
    bill_items,
    credit_items,
    edit_movements,
    lot_balances,
    movement,
    return_movements,
    same_id,
    void_movements,
)
from .state import State, current_id, find

BILL_TITLE = "ESTIMATED BILL"


def _bill(state: State, bill_id: int, action: str = "") -> Record:
    """The bill; with ``action``, only if it has not been voided."""
    bill = find(state, "sale_bills", bill_id)
    if bill is None:
        raise NotFound("This bill does not exist.")
    if action and bill.get("is_void"):
        raise Conflict(f"{bill['bill_number']} has been voided, so {action}.", code="bill_void")
    return bill


def _required(value: Any, message: str) -> str:
    text = clean_text(value)
    if not text:
        raise InvalidInput(message)
    return text


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _tax_mode(value: Any, default: str = "INTRA") -> str:
    mode = clean_text(value).upper() or default
    if mode not in ("INTRA", "INTER"):
        raise InvalidInput("Tax mode must be INTRA (CGST + SGST) or INTER (IGST).")
    return mode


def _first(*values: Any) -> Any:
    """The first value that was filled in."""
    return next((value for value in values if value is not None and value != ""), None)


# ---------- Checking the lines of a bill ----------

def _read_items(
    state: State, items: list[Record], stockist_id: int, in_stock: dict[int, float],
    expired_allowed: frozenset[int] = frozenset(), sold_on: date | None = None,
) -> list[Record]:
    """Bill lines with their amounts. ``in_stock`` is reduced as lines use up a lot.

    When an existing bill is edited, its own batches may have expired since (``expired_allowed``), and
    others only have to be in date on the day of the bill (``sold_on``).
    """
    if not items:
        raise InvalidInput("Add at least one item to the bill.")
    lines = []
    for item in items:
        lot = find(state, "stock_lots", item.get("lot_id"))
        if lot is None:
            raise InvalidInput("One of the batches on this bill no longer exists. Pick it again.")
        lot_id = int(lot["lot_id"])
        product = state["products"].get(str(lot["product_id"])) or {}
        name = product.get("canonical_name") or "(deleted product)"
        batch = f"{name} (batch {lot.get('batch_no') or '-'})"
        qty = parse_qty(item.get("qty"), f"Quantity of {name}")
        if qty <= 0:
            raise InvalidInput(f"Enter a quantity for {name}.")
        if not same_id(lot["stockist_id"], stockist_id):
            raise InvalidInput(f"{batch} belongs to another stockist.")
        if lot_id not in expired_allowed and expiry_status(lot.get("expiry_norm"), sold_on) == "EXPIRED":
            raise InvalidInput(f"{batch} expired in {lot['expiry_norm']} and cannot be sold. Write it off under Stock.")
        available = in_stock.get(lot_id, 0.0)
        if qty > available:
            raise InvalidInput(f"Only {qty_text(max(available, 0))} of {batch} in stock, but {qty_text(qty)} on the bill.", code="insufficient_stock")
        in_stock[lot_id] = round_qty(available - qty)

        mrp = parse_money(_first(item.get("mrp"), item.get("mrp_snapshot"), lot.get("mrp")), f"MRP of {name}")
        usual_ptr = lot.get("sale_rate") or lot.get("mrp") or lot.get("purchase_rate")
        ptr = parse_money(_first(item.get("ptr"), item.get("rate"), usual_ptr), f"PTR of {name}")
        if 0 < mrp < ptr:
            raise InvalidInput(f"DPCO rule: PTR ({rupees(ptr)}) of {name} cannot be higher than its MRP ({rupees(mrp)}).")
        bonus, discount = (
            parse_percent(item.get(key), f"{label} of {name}") for key, label in (("bonus_pct", "Bonus %"), ("discount_pct", "Discount %"))
        )
        gst = parse_percent(_first(item.get("gst_pct"), lot.get("gst_pct")), f"GST % of {name}")
        lines.append({
            "sale_item_id": new_id(),
            "lot_id": lot_id,
            "product_id": int(lot["product_id"]),
            "product_name_snapshot": name,
            "hsn_snapshot": lot.get("hsn_code") or product.get("hsn_code") or "",
            "pack_snapshot": lot.get("pack_size") or product.get("pack_size") or "",
            "batch_no_snapshot": lot.get("batch_no") or "",
            "expiry_snapshot": lot.get("expiry_norm") or lot.get("expiry_raw") or "",
            "mrp_snapshot": mrp,
            "qty": qty,
            "ptr": ptr,
            "bonus_pct": bonus,
            "discount_pct": discount,
            "gst_pct": gst,
            **line_amounts(qty, ptr, bonus, discount, gst),
        })
    return lines


def _totals(lines: list[Record]) -> dict[str, float]:
    def total(key: str) -> float:
        return round_money(sum(line[key] for line in lines))

    return {
        "subtotal": total("gross"), "bonus_total": total("bonus_amount"), "discount_total": total("discount_amount"),
        "tax_total": total("tax_amount"), "net_total": total("line_total"),
    }


def _party(names: NamedRecords, payload: dict[str, Any]) -> Record:
    """The party on a bill form: picked from the list, or typed by name. Fills in a missing phone or clinic."""
    name = payload.get("party_name")
    if not clean_name(name) and payload.get("party_id"):
        picked = names.get("parties", payload["party_id"])
        if picked is None:
            raise NotFound("The selected party no longer exists.")
        name = picked["name"]
    return names.contact("parties", name, phone=payload.get("party_phone"), clinic_name=payload.get("party_clinic"))


def _payment(amount: float, day: str, method: Any, reference: Any, note: Any, actor: str, now: str, **details: Any) -> Record:
    return {
        "payment_id": new_id(),
        "date": day,
        "amount": amount,
        "method": clean_text(method) or "Cash",
        "reference": clean_text(reference),
        "note": clean_text(note),
        "recorded_by": actor,
        "is_reversal": False,
        "reverses_payment_id": None,
        **details,
        "created_at": now,
    }


def _check_excess(amount: float, due: float, allowed: bool) -> None:
    """Catch the extra zero before it reaches the ledger."""
    if amount > due and not allowed:
        raise Conflict(
            f"{rupees(amount)} is more than the {rupees(due)} that is due. Record it only if the party really paid more.",
            code="excess_payment", due=due,
        )


def _describe(line: Record) -> str:
    return (
        f"{line['product_name_snapshot']} (batch {line.get('batch_no_snapshot') or '-'}): qty {qty_text(line['qty'])}, "
        f"bonus {qty_text(line.get('bonus_pct'))}%, MRP {money_text(line.get('mrp_snapshot'))}, "
        f"PTR {money_text(line.get('ptr', line.get('rate')))}, disc {qty_text(line.get('discount_pct'))}%, "
        f"GST {qty_text(line.get('gst_pct'))}% = {money_text(line['line_total'])}"
    )


class SalesOps(StoreEngine):
    # ---------- Create and edit ----------

    def create_sale_bill(self, payload: dict[str, Any], actor: str = "Owner", request_id: str = "") -> dict[str, Any]:
        def build(state: State, ids: Any) -> Change:
            now, today = utc_now_iso(), clock.today()
            names = NamedRecords(state)
            if payload.get("stockist_id"):
                stockist = names.get("stockists", payload["stockist_id"])
                if stockist is None:
                    raise NotFound("The selected stockist no longer exists.")
            else:
                stockist = names.contact("stockists", payload.get("stockist_name"))
            party = _party(names, payload)
            bill_date = require_date(payload.get("bill_date"), "Bill date")
            lines = _read_items(state, payload.get("items") or [], int(stockist["stockist_id"]), lot_balances(state))
            totals = _totals(lines)
            paid = parse_money(payload.get("amount_paid"), "Amount paid")
            _check_excess(paid, totals["net_total"], bool(payload.get("allow_excess")))

            number = int(state["counters"]["bill_number"]) + 1
            bill_number = f"EB-{today.year}-{number:04d}"
            bill = {
                "bill_id": new_id(),
                "bill_number": bill_number,
                "bill_title": BILL_TITLE,
                "stockist_id": int(stockist["stockist_id"]),
                "party_id": int(party["party_id"]),
                "bill_date": bill_date,
                "tax_mode": _tax_mode(payload.get("tax_mode")),
                **totals,
                "credit_total": 0.0,
                "credit_notes": [],
                "amount_paid": 0.0,
                "payment_status": "UNPAID",
                "payments": [_payment(
                    paid, bill_date, payload.get("payment_method"), payload.get("payment_reference"),
                    "Initial payment on bill creation", actor, now,
                )] if paid else [],
                "revision_no": 1,
                "modification_log": [],
                "notes": clean_text(payload.get("notes")),
                "is_void": 0,
                "void_reason": "",
                "pdf_rel_path": f"{bill_date[:7]}/{bill_number}_{slugify(party['name'])}.pdf",
                "created_by": actor,
                "created_at": now,
                "updated_at": now,
            }
            refresh_payment_totals(bill)
            moves = []
            for line in lines:
                line["bill_id"] = bill["bill_id"]
                moves.append(movement(ids, line["lot_id"], "OUT", -line["qty"], f"Sold on {bill_number}", now, sale_bill_id=bill["bill_id"]))
            return Change({
                "new_entities": names.payload()["new_entities"], "bill": bill, "items": lines, "movements": moves,
                "counters": {"bill_number": number},
            }, bill["bill_id"])

        return self.get_sale_bill(self.commit("sale_created", build, request_id=request_id))

    def modify_sale_bill(self, bill_id: int, payload: dict[str, Any], actor: str = "Owner", request_id: str = "") -> dict[str, Any]:
        """Replace the lines and header of a bill, correct the stock, and keep a log of what changed."""
        reason = _required(payload.get("reason"), "Enter why the bill is being changed.")

        def build(state: State, ids: Any) -> Change:
            old = _bill(state, bill_id, "it cannot be changed")
            if old.get("credit_notes"):
                raise Conflict("This bill already has a credit note, so it cannot be edited. Issue another credit note instead.", code="has_credit_note")
            seen = payload.get("expected_revision_no")
            if seen is not None and int(seen) != int(old.get("revision_no") or 1):
                raise Conflict("This bill was changed by somebody else while you were editing. Open it again.", code="bill_changed")
            now, old_items = utc_now_iso(), bill_items(state, old["bill_id"])
            in_stock = lot_balances(state)
            for item in old_items:  # these units are available for the new version of the bill
                in_stock[int(item["lot_id"])] = round_qty(in_stock.get(int(item["lot_id"]), 0.0) + float(item["qty"]))
            names = NamedRecords(state)
            party = _party(names, {"party_id": old["party_id"], **{key: value for key, value in payload.items() if value is not None}})
            lines = _read_items(
                state, payload.get("items") or [], int(old["stockist_id"]), in_stock,
                expired_allowed=frozenset(int(item["lot_id"]) for item in old_items), sold_on=_day(old.get("bill_date")),
            )
            for line in lines:
                line["bill_id"] = int(old["bill_id"])
            revision = int(old.get("revision_no") or 1) + 1
            new = {
                **old,
                **_totals(lines),
                "party_id": int(party["party_id"]),
                "bill_date": require_date(payload["bill_date"], "Bill date") if payload.get("bill_date") else old["bill_date"],
                "tax_mode": _tax_mode(payload.get("tax_mode"), old.get("tax_mode") or "INTRA"),
                "notes": clean_text(payload["notes"]) if payload.get("notes") is not None else old.get("notes") or "",
                "revision_no": revision,
                "updated_at": now,
            }
            entry = {
                "revision_no": revision,
                "modified_at": now,
                "modified_by": actor,
                "reason": reason,
                "prev_net_total": round_money(old.get("net_total")),
                "new_net_total": new["net_total"],
                "changes": self._differences(state, old, new, party, old_items, lines) or ["Saved without changes"],
            }
            new["modification_log"] = [*(old.get("modification_log") or []), entry]
            refresh_payment_totals(new)
            return Change({
                "new_entities": names.payload()["new_entities"], "bill": new, "items": lines,
                "movements": edit_movements(new, old_items, lines, reason, now, ids),
            }, int(old["bill_id"]))

        self.commit("sale_modified", build, request_id=request_id)
        return self.get_sale_bill(bill_id)

    @staticmethod
    def _differences(state: State, old: Record, new: Record, party: Record, old_items: list[Record], lines: list[Record]) -> list[str]:
        old_party = state["parties"].get(str(old["party_id"])) or {}
        pairs = (
            ("Party", old_party.get("name") or "-", party["name"]),
            ("Date", old.get("bill_date") or "-", new["bill_date"]),
            ("Tax", old.get("tax_mode") or "INTRA", new["tax_mode"]),
            ("Notes", old.get("notes") or "-", new["notes"] or "-"),
            ("Net total", rupees(old.get("net_total")), rupees(new["net_total"])),
        )
        changes = [f"{label}: {before} -> {after}" for label, before, after in pairs if before != after]
        before, after = Counter(map(_describe, old_items)), Counter(map(_describe, lines))
        changes += [f"Removed: {line}" for line in (before - after).elements()]
        changes += [f"Added: {line}" for line in (after - before).elements()]
        return changes

    # ---------- Money ----------

    def record_bill_payment(
        self, bill_id: int, amount: Any, pay_date: str = "", method: str = "Cash", reference: str = "", note: str = "",
        actor: str = "Owner", allow_excess: bool = False, request_id: str = "",
    ) -> dict[str, Any]:
        paid = parse_money(amount)
        if paid <= 0:
            raise InvalidInput("Enter an amount greater than zero.")
        day = require_date(pay_date, "Payment date")

        def build(state: State, _ids: Any) -> Change:
            bill = _bill(state, bill_id, "it cannot take payments")
            _check_excess(paid, balances(bill)["balance_due"], allow_excess)
            return _ledger_change(bill, _payment(paid, day, method, reference, note, actor, utc_now_iso()))

        self.commit("payment_recorded", build, request_id=request_id)
        return self.get_sale_bill(bill_id)

    def record_refund(
        self, bill_id: int, amount: Any, pay_date: str = "", method: str = "Cash", reference: str = "", note: str = "",
        actor: str = "Owner", request_id: str = "",
    ) -> dict[str, Any]:
        """Money given back after a return, a void or an overpayment."""
        refund = parse_money(amount)
        if refund <= 0:
            raise InvalidInput("Enter an amount greater than zero.")
        day = require_date(pay_date, "Refund date")

        def build(state: State, _ids: Any) -> Change:
            bill = _bill(state, bill_id)
            due = balances(bill)["refund_due"]
            if refund > due:
                raise InvalidInput(f"Only {rupees(due)} is due back to the party.")
            return _ledger_change(bill, _payment(-refund, day, method, reference, note or "Refund", actor, utc_now_iso(), kind="refund"))

        self.commit("payment_recorded", build, request_id=request_id)
        return self.get_sale_bill(bill_id)

    def reverse_bill_payment(self, bill_id: int, payment_id: int, reason: str, actor: str = "Owner", request_id: str = "") -> dict[str, Any]:
        """Cancel a wrong ledger entry with an opposite one; nothing is ever deleted."""
        note = _required(reason, "Enter why this payment is being reversed.")

        def build(state: State, _ids: Any) -> Change:
            bill = _bill(state, bill_id)
            target = int(current_id(state, "reverses_payment_id", payment_id))
            entry = next((row for row in bill["payments"] if same_id(row["payment_id"], target)), None)
            if entry is None:
                raise NotFound("This payment does not exist.")
            if entry.get("is_reversal"):
                raise InvalidInput("This entry is itself a reversal.")
            if any(same_id(row.get("reverses_payment_id"), target) for row in bill["payments"]):
                raise Conflict("This payment has already been reversed.", code="already_reversed")
            amount = round_money(entry["amount"])
            return _ledger_change(bill, _payment(
                -amount, clock.today().isoformat(), entry.get("method"), "Reversal",
                f"Reversal of {rupees(abs(amount))} dated {entry.get('date') or '-'}: {note}", actor, utc_now_iso(),
                is_reversal=True, reverses_payment_id=target,
            ))

        self.commit("payment_recorded", build, request_id=request_id)
        return self.get_sale_bill(bill_id)

    # ---------- Returns and voiding ----------

    def create_sale_return(self, bill_id: int, items: list[Record], reason: str, actor: str = "Owner", request_id: str = "") -> dict[str, Any]:
        """Credit note for goods that came back. Damaged and expired goods do not go back into stock."""
        note_reason = _required(reason, "Enter why the goods are being returned.")
        requests = []
        for item in items:
            condition = clean_text(item.get("condition")).upper() or "SALEABLE"
            if condition not in RETURN_CONDITIONS:
                raise InvalidInput(f"Condition must be one of: {', '.join(RETURN_CONDITIONS)}.")
            qty = parse_qty(item.get("qty"), "Returned quantity")
            if qty > 0:
                requests.append({"sale_item_id": item["sale_item_id"], "qty": qty, "condition": condition})
        if not requests:
            raise InvalidInput("Enter the quantity that came back for at least one item.")

        def build(state: State, ids: Any) -> Change:
            bill = _bill(state, bill_id, "nothing can be returned on it")
            now, today = utc_now_iso(), clock.today()
            lines = credit_items(state, bill, [
                {**request, "sale_item_id": current_id(state, "sale_item_id", request["sale_item_id"])} for request in requests
            ])
            number = int(state["counters"]["credit_note_no"]) + 1
            note = {
                "cn_number": f"CN-{today.year}-{number:04d}",
                "date": today.isoformat(),
                "amount": round_money(sum(line["credit_amount"] for line in lines)),
                "reason": note_reason,
                "recorded_by": actor,
                "items": lines,
                "created_at": now,
            }
            return Change({
                "bill_id": int(bill["bill_id"]), "credit_note": note, "movements": return_movements(state, bill, note, ids),
                "counters": {"credit_note_no": number}, "updated_at": now,
            }, int(bill["bill_id"]))

        self.commit("sale_return_recorded", build, request_id=request_id)
        return self.get_sale_bill(bill_id)

    def void_sale_bill(self, bill_id: int, reason: str, actor: str = "Owner", request_id: str = "") -> dict[str, Any]:
        note = _required(reason, "Enter why this bill is being voided.")

        def build(state: State, ids: Any) -> Change:
            bill = _bill(state, bill_id, "it cannot be voided again")
            now, text = utc_now_iso(), f"{note} (by {actor})"
            moves = void_movements(state, bill, text, now, ids)
            return Change({
                "bill_id": int(bill["bill_id"]), "void_reason": text, "updated_at": now, "movements": moves,
                "max_movement_id": max((move["movement_id"] for move in moves), default=0),  # read by older versions
            }, int(bill["bill_id"]))

        self.commit("sale_voided", build, request_id=request_id)
        return self.get_sale_bill(bill_id)

    # ---------- Reading ----------

    def get_sale_bill(self, bill_id: int) -> dict[str, Any]:
        """Everything the bill page, the PDF and the share text need."""
        with self._lock:
            state = self._state
            bill = _bill(state, bill_id)
            result = {**bill, **balances(bill)}
            for table, prefix in (("stockists", "stockist"), ("parties", "party")):
                contact = state[table].get(str(bill.get(f"{prefix}_id"))) or {}
                result[f"{prefix}_name"] = contact.get("name") or ""
                for key in CONTACTS[table][2]:
                    result[f"{prefix}_{key.removesuffix('_name')}"] = contact.get(key) or ""
            result["credit_notes"] = [dict(note) for note in bill["credit_notes"]]
            result["modification_log"] = list(bill["modification_log"])
            result["payments"] = _running_ledger(bill)
            returned = returned_by_item(bill)
            result["items"] = [_item_details(state, item, returned) for item in bill_items(state, bill["bill_id"])]
            result["gst_summary"] = gst_summary(result["items"], result["tax_mode"])
            return result

    def list_sale_bills(
        self, stockist_id: int | None = None, party_id: int | None = None, status: str = "", date_from: str = "", date_to: str = "",
        search: str = "", limit: int | None = None, offset: int = 0,
    ) -> dict[str, Any]:
        """Bills, newest first. The summary covers every match, also when ``limit`` returns only a part.

        ``status`` is UNPAID, PARTIAL, PAID or VOID, or DUE / REFUND_DUE for bills with money outstanding.
        """
        status, words = clean_text(status).upper(), normalize_text(search).split()
        by_balance = {"DUE": "balance_due", "REFUND_DUE": "refund_due"}.get(status)
        with self._lock:
            state = self._state
            item_counts = Counter(int(item["bill_id"]) for item in state["sale_bill_items"].values())
            bills, sums = [], Counter()
            for bill in sorted(state["sale_bills"].values(), key=lambda bill: int(bill["bill_id"]), reverse=True):
                day = bill.get("bill_date") or ""
                if (
                    (stockist_id and not same_id(bill.get("stockist_id"), stockist_id)) or (party_id and not same_id(bill.get("party_id"), party_id))
                    or (status and not by_balance and bill.get("payment_status") != status)
                    or (date_from and day < date_from) or (date_to and day > date_to)
                ):
                    continue
                stockist = state["stockists"].get(str(bill.get("stockist_id"))) or {}
                party = state["parties"].get(str(bill.get("party_id"))) or {}
                texts = (bill["bill_number"], bill.get("renumbered_from"), stockist.get("name"), party.get("name"), party.get("clinic_name"), party.get("phone"))
                haystack = " ".join(text for text in texts if text).lower()
                if not all(word in haystack for word in words):
                    continue
                money = balances(bill)
                if by_balance and not money[by_balance]:
                    continue
                if bill.get("is_void"):
                    sums["void"] += 1
                else:
                    sums["billed"] += money["effective_net"]
                    sums["paid"] += float(bill["amount_paid"])
                    sums["due"] += money["balance_due"]
                sums["refund"] += money["refund_due"]
                sums["count"] += 1
                if sums["count"] <= offset or (limit is not None and len(bills) >= limit):
                    continue
                bills.append({
                    **{key: value for key, value in bill.items() if not isinstance(value, (list, dict))},
                    **money,
                    "stockist_name": stockist.get("name") or "",
                    "party_name": party.get("name") or "",
                    "party_clinic": party.get("clinic_name") or "",
                    "party_phone": party.get("phone") or "",
                    "party_gstin": party.get("gstin") or "",
                    "item_count": item_counts[int(bill["bill_id"])],
                    "payment_count": len(bill["payments"]),
                    "credit_note_count": len(bill["credit_notes"]),
                })
            return {
                "bills": bills,
                "summary": {
                    "count": sums["count"],
                    "void_count": sums["void"],
                    "total_billed": round_money(sums["billed"]),
                    "total_paid": round_money(sums["paid"]),
                    "total_due": round_money(sums["due"]),
                    "total_refund_due": round_money(sums["refund"]),
                },
            }


def _ledger_change(bill: Record, entry: Record) -> Change:
    return Change({"bill_id": int(bill["bill_id"]), "payment": entry, "updated_at": entry["created_at"]}, int(bill["bill_id"]))


def _running_ledger(bill: Record) -> list[Record]:
    """Payments with the running total after each of them."""
    reversed_ids = {int(row["reverses_payment_id"]) for row in bill["payments"] if row.get("reverses_payment_id")}
    rows, paid = [], 0.0
    for entry in bill["payments"]:
        paid = round_money(paid + float(entry.get("amount") or 0))
        rows.append({
            **entry, "running_paid": paid, "running_due": max(round_money(payable(bill) - paid), 0.0),
            "is_reversed": int(entry["payment_id"]) in reversed_ids,
        })
    return rows


def _item_details(state: State, item: Record, returned: dict[int, tuple[float, float]]) -> Record:
    lot = state["stock_lots"].get(str(item["lot_id"])) or {}
    doc = state["source_documents"].get(str(lot.get("source_doc_id"))) or {}
    company = state["companies"].get(str(lot.get("company_id"))) or {}
    came_back = returned.get(int(item["sale_item_id"]), (0.0, 0.0))[0]
    return {
        **item,
        "ptr": item.get("ptr", item.get("rate", 0)),
        "bonus_pct": item.get("bonus_pct") or 0.0,
        "bonus_amount": item.get("bonus_amount") or 0.0,
        "hsn_snapshot": item.get("hsn_snapshot") or lot.get("hsn_code") or "",
        "pack_snapshot": item.get("pack_snapshot") or lot.get("pack_size") or "",
        "returned_qty": came_back,
        "returnable_qty": max(round_qty(float(item["qty"]) - came_back), 0.0),
        "source_doc_id": lot.get("source_doc_id"),
        "source_bill_no": doc.get("bill_no") or "",
        "source_company_name": company.get("name") or doc.get("company_name_raw") or "",
    }
