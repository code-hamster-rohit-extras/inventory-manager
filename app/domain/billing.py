"""Bill arithmetic. The browser preview (static/js/money.js) follows exactly the same steps."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from .values import round_money, round_qty

_PAISA = Decimal("0.01")
RETURN_CONDITIONS = ("SALEABLE", "DAMAGED", "EXPIRED")


def _dec(value: Any) -> Decimal:
    return Decimal(repr(float(value or 0)))


def _paise(value: Decimal) -> Decimal:
    return value.quantize(_PAISA, ROUND_HALF_UP)


def line_amounts(qty: float, ptr: float, bonus_pct: float, discount_pct: float, gst_pct: float) -> dict[str, float]:
    """Qty x PTR, less bonus %, less discount %, plus GST %.

    Every step is rounded to the paisa before the next one, so the printed lines always add up to
    the printed totals.
    """
    gross = _paise(_dec(qty) * _dec(ptr))
    bonus = _paise(gross * _dec(bonus_pct) / 100)
    discount = _paise((gross - bonus) * _dec(discount_pct) / 100)
    taxable = gross - bonus - discount
    tax = _paise(taxable * _dec(gst_pct) / 100)
    return {
        "gross": float(gross),
        "bonus_amount": float(bonus),
        "discount_amount": float(discount),
        "taxable_amount": float(taxable),
        "tax_amount": float(tax),
        "line_total": float(taxable + tax),
    }


def stored_tax_parts(item: dict[str, Any]) -> tuple[float, float]:
    """(taxable, tax) of a saved bill line, including lines saved before these amounts were stored."""
    if "tax_amount" in item:
        return round_money(item.get("taxable_amount")), round_money(item["tax_amount"])
    gross = float(item.get("qty") or 0) * float(item.get("ptr") or 0)
    after_bonus = gross * (1 - float(item.get("bonus_pct") or 0) / 100)
    taxable = after_bonus * (1 - float(item.get("discount_pct") or 0) / 100)
    tax = round_money(taxable * float(item.get("gst_pct") or 0) / 100)
    return round_money(float(item.get("line_total") or 0) - tax), tax


def gst_summary(items: list[dict[str, Any]], tax_mode: str) -> list[dict[str, float]]:
    """Taxable value and tax per GST rate: CGST + SGST within a state, IGST between states."""
    buckets: dict[float, dict[str, float]] = {}
    for item in items:
        rate = round_money(item.get("gst_pct"))
        taxable, tax = stored_tax_parts(item)
        row = buckets.setdefault(rate, {"gst_pct": rate, "taxable": 0.0, "cgst": 0.0, "sgst": 0.0, "igst": 0.0, "total_tax": 0.0})
        row["taxable"] = round_money(row["taxable"] + taxable)
        row["total_tax"] = round_money(row["total_tax"] + tax)
    for row in buckets.values():
        if tax_mode == "INTER":
            row["igst"] = row["total_tax"]
        else:
            row["cgst"] = round_money(row["total_tax"] / 2)
            row["sgst"] = round_money(row["total_tax"] - row["cgst"])
    return [buckets[rate] for rate in sorted(buckets)]


def credit_for_return(line_total: float, sold_qty: float, returned_qty: float, credited: float, return_qty: float) -> float:
    """Credit for returning part of a line. The last part gets the remainder, so a full return is exact."""
    remaining = round_money(line_total - credited)
    if round_qty(returned_qty + return_qty) >= round_qty(sold_qty):
        return max(remaining, 0.0)
    share = float(_paise(_dec(line_total) * _dec(return_qty) / _dec(sold_qty)))
    return max(min(share, remaining), 0.0)


def returned_by_item(bill: dict[str, Any]) -> dict[int, tuple[float, float]]:
    """sale_item_id -> (quantity already returned, amount already credited)."""
    totals: dict[int, tuple[float, float]] = {}
    for note in bill.get("credit_notes") or []:
        for item in note.get("items") or []:
            key = int(item["sale_item_id"])
            qty, credited = totals.get(key, (0.0, 0.0))
            totals[key] = (
                round_qty(qty + float(item.get("qty") or 0)),
                round_money(credited + float(item.get("credit_amount") or 0)),
            )
    return totals


def refresh_payment_totals(bill: dict[str, Any]) -> None:
    """Recompute paid / credited totals and the status from the ledger entries on the bill."""
    credit = round_money(sum(float(note.get("amount") or 0) for note in bill.get("credit_notes") or []))
    paid = max(round_money(sum(float(entry.get("amount") or 0) for entry in bill.get("payments") or [])), 0.0)
    bill["credit_total"] = credit
    bill["amount_paid"] = paid
    if bill.get("is_void"):
        bill["payment_status"] = "VOID"
    elif paid >= payable(bill):
        bill["payment_status"] = "PAID"
    else:
        bill["payment_status"] = "PARTIAL" if paid > 0 else "UNPAID"


def payable(bill: dict[str, Any]) -> float:
    """What the party owes in total after credit notes; nothing on a voided bill."""
    if bill.get("is_void"):
        return 0.0
    return max(round_money(float(bill.get("net_total") or 0) - float(bill.get("credit_total") or 0)), 0.0)


def balances(bill: dict[str, Any]) -> dict[str, float]:
    due = round_money(payable(bill) - float(bill.get("amount_paid") or 0))
    return {
        "effective_net": max(round_money(float(bill.get("net_total") or 0) - float(bill.get("credit_total") or 0)), 0.0),
        "balance_due": max(0.0, due),
        "refund_due": max(0.0, -due),
    }
