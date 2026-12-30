"""CSV files that open correctly in Excel."""
from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from typing import Any

_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def _cell(value: Any) -> Any:
    """Excel would run a text such as ``=HYPERLINK(...)``. Numbers are left alone."""
    return f"'{value}" if isinstance(value, str) and value.startswith(_FORMULA_STARTS) else value


def csv_file(head: list[str], rows: Iterable[list[Any]]) -> bytes:
    """With the mark at the start that makes Excel read Hindi and other letters correctly."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(head)
    writer.writerows([_cell(value) for value in row] for row in rows)
    return buffer.getvalue().encode("utf-8-sig")


def register_csv(bills: list[dict[str, Any]]) -> bytes:
    """All bills of the register, one per line."""
    columns = (
        ("Bill Number", "bill_number"), ("Revision", "revision_no"), ("Date", "bill_date"), ("Stockist", "stockist_name"),
        ("Party", "party_name"), ("Clinic/Business", "party_clinic"), ("Party GSTIN", "party_gstin"), ("Items", "item_count"),
        ("Subtotal", "subtotal"), ("Bonus", "bonus_total"), ("Discount", "discount_total"), ("Tax", "tax_total"), ("Net Total", "net_total"),
        ("Credit Notes", "credit_total"), ("Paid", "amount_paid"), ("Balance Due", "balance_due"), ("Refund Due", "refund_due"),
        ("Payments", "payment_count"), ("Status", "payment_status"),
    )
    return csv_file([label for label, _ in columns], ([bill.get(key, "") for _, key in columns] for bill in bills))


def stock_csv(groups: list[dict[str, Any]]) -> bytes:
    """One line per batch."""
    columns = (
        ("Stockist", "stockist_name"), ("Batch", "batch_no"), ("Expiry", "expiry_norm"), ("Expiry Status", "expiry_status"),
        ("Purchase Rate", "purchase_rate"), ("MRP", "mrp"), ("PTR / Sale Rate", "sale_rate"), ("Available Qty", "available_qty"),
        ("Initial Qty", "initial_qty"), ("Free Qty", "free_qty"), ("Stock Value", "stock_value"), ("Origin Company", "company_name"),
        ("Source Bill No", "source_bill_no"), ("Source Bill Date", "source_bill_date"), ("Entry Mode", "source_entry_mode"),
    )
    return csv_file(["Product", "Manufacturer", *(label for label, _ in columns)], (
        [group["canonical_name"], group["manufacturer"], *(lot[key] or lot.get("expiry_raw", "") if key == "expiry_norm" else lot[key] for _, key in columns)]
        for group in groups for lot in group["lots"]
    ))
